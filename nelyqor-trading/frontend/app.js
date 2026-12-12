// Nelyqor Trading — PWA de contrôle. Aucune clé d'échange ici : uniquement l'API authentifiée du serveur.
// Refonte graphique : présentation seulement. Les calculs, commandes, signatures et protections sont inchangés.
import { DEMO } from "./demo.js?v=20261212-30";
import { ICON, LOGO } from "./icons.js?v=20261212-30";
import { signCommand } from "./sig.js?v=20261212-30";
import { autoriser, creer, faceIdDisponible, sha256hex } from "./passkey.js?v=20261212-30";
import { fluxDirect, fusionnerBougies } from "./direct.js?v=20261212-30";
import { DUREE_PERIODE, PERIODES_COURBE, courbe as courbePrix, fenetre, fusionBougies, fusionTransactions } from "./courbe.js?v=20261212-30";
import { PERIODES_G, PERIODE_DEFAUT, UNITES, chandeliers, decimales, fusionDirect, mme, nbBougies, nomStrategie, periodePossible, prixFmt, rsiDernier, scenarios, objectifPrix } from "./position.js?v=20261212-30";
import { COULEURS_PF, IMPACT, IMPORTANCE, MAJORS_N, PERIODES, PERIODES_PF, badgeColor, cheminMonotone, pfGeom, baseOf, courbeGeom, filterMarkets, filterNews, linePoints, relTime, safeHttps, toggleFavori } from "./ui.js?v=20261212-30";
import { copier, exporter, fEur, fPct, htmlBilan, partager, toileOperation } from "./bilan.js?v=20261212-30";
import { HELP, RISK_CUT, alertsFrom, causeDonnees, modeInfo, pnlCoherence, positionRows, riskSummary } from "./vue.js?v=20261212-30";

const $ = (s) => document.querySelector(s);
const esc = (v) => String(v ?? "—").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const eur = (v) => (v === null || v === undefined || v === "" ? "—" : Number(v).toLocaleString("fr-FR", { style: "currency", currency: "EUR", minimumFractionDigits: 2, maximumFractionDigits: 2 }));
// PATCH 17 : même précision que les fiches (decimales : 6 chiffres significatifs sous 1 €) ; avant, 8 décimales au plus
// -> un jeton à 0,0000006 € s'affichait « 0,00000060 € » (2 chiffres), et ses variations étaient invisibles
const price = (v) => (v === null || v === undefined || v === "" || !Number.isFinite(Number(v)) ? "—" : Number(v).toLocaleString("fr-FR", { style: "currency", currency: "EUR", minimumFractionDigits: Math.min(2, decimales(v)), maximumFractionDigits: decimales(v) }));
const pct = (v) => (v === null || v === undefined || isNaN(v) ? "—" : (Number(v) * 100).toLocaleString("fr-FR", { maximumFractionDigits: 2 }) + "\u202f%");
const spct = (v) => (v === null || v === undefined || isNaN(v) ? "—" : (Number(v) > 0 ? "+" : "") + pct(v));
const cls = (v) => (Number(v) > 0 ? "good" : Number(v) < 0 ? "bad" : "");
const paris = (ms) => (ms ? new Date(ms).toLocaleString("fr-FR", { timeZone: "Europe/Paris" }) : "—");

const demo = new URLSearchParams(location.search).has("demo");
let csrf = sessionStorage.getItem("csrf") || "";
let tab = "accueil";
let lastStatus = null;
let NOMS = null;
const store = { get(k, d) { try { return JSON.parse(localStorage.getItem(k)) ?? d; } catch (_) { return d; } }, set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch (_) { /* privé */ } } };
const ui = { mFiltre: "tous", mQ: "", mOpen: new Set(), mData: null, nFiltre: "toutes", nData: null, nOpen: new Set(), held: [] };

// PATCH 12 — couche réseau : (1) une requête identique en cours est PARTAGÉE (aucun doublon) ; (2) les dernières
// réponses sont gardées EN MÉMOIRE (jamais sur le disque) pour afficher une page immédiatement, puis la relire en
// arrière-plan ; leur âge est affiché (« données d'il y a … — actualisation ») : rien de périmé n'est présenté comme
// actuel. Toute commande (POST) vide ce cache. Session, sel de signature, état des commandes et exports : jamais en cache.
const CACHE = new Map(), EN_VOL = new Map();
const FRAIS_MS = 8000;          // au-delà, une donnée affichée depuis le cache est relue en arrière-plan et signalée
const SANS_CACHE = [/^\/api\/commands\//, /^\/api\/command_salt/, /^\/api\/export\//, /^\/api\/session/];
let rapide = false;             // pendant la construction d'une page : réponses en mémoire acceptées
let aRelire = [];               // relectures déclenchées par la page en cours de construction
let ageAffiche = 0;             // âge de la donnée la plus ancienne affichée depuis le cache (ms)
// PATCH 17 (P0) : aucune requête ne peut rester en attente indéfiniment (avant : pas de délai ; une API lente laissait
// l'onglet sur l'animation de chargement sans fin). Au-delà du délai : erreur explicite et nouvel essai automatique.
const DELAI_REQUETE_MS = 15000;
// PATCH 17 (P0) : une donnée SECONDAIRE ne retarde jamais l'affichage de plus de `ms` : passé ce délai, la page
// s'affiche sans elle (signalé) ; la requête continue et remplit la mémoire pour la prochaine actualisation
function avecDelai(pr, ms, defaut) {
  return Promise.race([pr.catch(() => defaut), new Promise((ok) => setTimeout(() => ok(defaut), ms))]);
}
// PATCH 17 (P0) : retour du réseau -> la page en erreur est relue immédiatement (sans attendre le prochain essai)
window.addEventListener("online", () => { if ($("#err-relire") && visible()) render({ frais: true }); });
function visible() { return document.visibilityState !== "hidden"; }
async function reseau(path, opts = {}) {
  const ctl = new AbortController();
  const minuteur = setTimeout(() => ctl.abort(), opts.delai || DELAI_REQUETE_MS);
  let r;
  try {
    r = await fetch(path, {
      credentials: "same-origin", ...opts, signal: ctl.signal,
      headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf, ...(opts.headers || {}) },
    });
  } catch (e) {
    throw new Error(e && e.name === "AbortError" ? "le serveur ne répond pas (délai dépassé)" : "connexion au serveur impossible (réseau)");
  } finally { clearTimeout(minuteur); }
  if (r.status === 401) { showLogin(csrf ? "Votre session a expiré (2 h sans activité ou 12 h depuis la connexion) : reconnectez-vous." : ""); throw new Error("auth"); }
  const ct = r.headers.get("content-type") || "";
  const body = ct.includes("json") ? await r.json() : await r.text();
  if (!r.ok) throw new Error(body.error || r.statusText);
  return body;
}
function charger(path) {
  if (EN_VOL.has(path)) return EN_VOL.get(path);
  const pr = reseau(path).then((d) => { CACHE.set(path, { t: Date.now(), d }); return d; }).finally(() => EN_VOL.delete(path));
  EN_VOL.set(path, pr);
  return pr;
}
async function api(path, opts = {}) {
  if (demo) return DEMO(path);
  if (opts.method && opts.method !== "GET") {
    try { return await reseau(path, opts); } finally { CACHE.clear(); }  // l'état a pu changer : tout est à relire
  }
  if (opts.frais || SANS_CACHE.some((rx) => rx.test(path))) return reseau(path, opts);
  const c = CACHE.get(path);
  if (rapide && c) {
    const age = Date.now() - c.t;
    if (age > FRAIS_MS) { aRelire.push(charger(path)); ageAffiche = Math.max(ageAffiche, age); }
    return structuredClone(c.d);
  }
  return structuredClone(await charger(path));
}
const post = (p, b = {}) => api(p, { method: "POST", body: JSON.stringify(b) });

// Noms des cryptos et logos disponibles (fichiers locaux, licence CC0) : chargés une fois.
async function noms() {
  if (NOMS) return NOMS;
  try { NOMS = await (await fetch("crypto/noms.json")).json(); } catch (_) { NOMS = {}; }
  return NOMS;
}
// Logo officiel si disponible localement ; sinon pastille aux initiales (jamais un faux logo).
function coin(sym, sm = false) {
  const b = baseOf(sym);
  if (NOMS && NOMS[b]) return `<img class="coin${sm ? " sm" : ""}" src="crypto/${esc(b.toLowerCase())}.svg" alt="" loading="lazy">`;
  const t = b.slice(0, 4);  // PATCH 9 : symbole de 4 lettres réduit pour rester DANS le cercle (ex. PUMP)
  return `<span class="coin badge${sm ? " sm" : ""}${t.length >= 4 ? " l4" : ""}" style="background:${badgeColor(b)}" aria-hidden="true">${esc(t)}</span>`;
}

// La signature utilise la PHRASE DE SIGNATURE, distincte du mot de passe de connexion et jamais envoyée :
// le mot de passe transite par l'API ; s'il servait à signer, une API compromise pourrait forger les commandes.
async function signed(command, fields, phrase, password) {
  if (demo) return {};
  if (!phrase) throw new Error("phrase de signature requise");
  phrase = phrase.normalize("NFC");   // PATCH 14.2 : accents saisis de façon identique quel que soit le clavier
  if (password && phrase === password.normalize("NFC")) throw new Error("la phrase de signature doit différer du mot de passe");
  // sel servi par Caddy depuis un fichier en lecture seule (hors de portée de l'API). Phase 6 (contre-expertise
  // D3) : AUCUN repli silencieux sur l'API en production — un sel fourni par une API compromise permettrait de
  // dériver une autre clé ; repli toléré seulement en développement local (serveur de l'API, sans Caddy).
  let salt = "";
  try { const r = await fetch("/meta/command_salt", { cache: "no-store" }); if (r.ok) salt = (await r.text()).trim(); } catch (_) { /* réseau */ }
  if (!salt) {
    const dev = ["localhost", "127.0.0.1"].includes(location.hostname) && location.protocol === "http:";
    if (!dev) throw new Error("ALERTE SÉCURITÉ : sel de signature indisponible via /meta/command_salt (Caddy) — signature refusée");
    console.warn("sel de signature lu via l'API (développement local uniquement)");
    salt = (await api("/api/command_salt")).salt;
  }
  const iterations = 600000;
  if (!salt) return {}; // le moteur refusera alors les commandes sensibles réelles
  return signCommand(command, fields, phrase, salt, iterations);
}

async function waitCommand(id) {
  for (let i = 0; i < 30; i++) {
    const c = await api(`/api/commands/${id}`, { frais: true });
    if (c.status === "done") return c.result;
    await new Promise((r) => setTimeout(r, 1500));
  }
  return { ok: false, reasons: ["le moteur n'a pas traité la commande (moteur arrêté ?)"] };
}

// bouton d'aide « ? » : explication courte en français simple (HELP, vue.js)
const q = (k) => `<button type="button" class="q" data-help="${k}" aria-label="Aide : ${esc(HELP[k][0])}">?</button>`;

// Bandeau PERMANENT du mode (hors de la vue) : bleu = SIMULATION, ROUGE = ARGENT RÉEL (+ cadre rouge), gris = inconnu.
function setMode(st) {
  const mi = demo ? { kind: "sim", titre: "SIMULATION", detail: "démo : données fictives" } : modeInfo(st);
  const el = $("#mode");
  el.className = `mode ${mi.kind}`;
  el.innerHTML = `<b>${esc(mi.titre)}</b><span>${esc(mi.detail)}</span>${q("mode")}`;
  document.body.classList.toggle("mode-real", mi.kind === "real");
  document.body.classList.toggle("mode-sim", mi.kind === "sim");
  bindHelp(el);
}

function bindHelp(root = document) {
  root.querySelectorAll("[data-help]").forEach((b) => { b.onclick = (e) => { e.stopPropagation(); const h = HELP[b.dataset.help]; sheet(`<h2>${esc(h[0])}</h2><p class="help">${esc(h[1])}</p>`); }; });
}

function banner(st) {
  const b = $("#banner");
  b.className = "banner";
  setMode(st);
  if (demo) { b.textContent = "MODE DÉMO — DONNÉES FICTIVES, AUCUNE VALEUR RÉELLE"; b.classList.add("show", "demo"); return; }
  if (!st) return;
  if (st.moteur_perime) { b.textContent = st.moteur_vivant ? `DONNÉES DE MARCHÉ PÉRIMÉES — ${causeDonnees(st) || `dernière donnée : ${st.derniere_donnee_marche ?? "jamais"}`}` : `DONNÉES PÉRIMÉES — moteur silencieux depuis ${st.dernier_heartbeat ?? "toujours"}`; b.classList.add("show", "stale"); return; }
  if (st.mode === "real") { b.textContent = "ARGENT RÉEL — le capital peut être intégralement perdu"; b.classList.add("show", "real"); }
}

function statePill(s) {
  const m = { SIMULATION: ["sim", "SIMULATION"], REEL_AUTORISE: ["real", "RÉEL"], PAUSE_NOUVELLES_ENTREES: ["pause", "PAUSE ENTRÉES"], RECONCILIATION: ["pause", "RÉCONCILIATION"], INCIDENT: ["inc", "INCIDENT"] }[s] || ["sim", s];
  return `<span class="pill ${m[0]}">${esc(m[1])}</span>`;
}

const pageHead = (icon, title, sub, right = "") => `<div class="page-head">${icon}<div class="grow"><h1>${esc(title)}</h1>${sub ? `<div class="sub">${esc(sub)}</div>` : ""}</div>${right}</div>`;
const icoBox = (svg) => `<span class="gen-ico">${svg}</span>`;

// Courbe du capital : aire dégradée + ligne (vert si hausse sur la période, rouge sinon) ; min et max affichés.
let gradSeq = 0;
function chart(points) {
  const lp = linePoints((points || []).map((p) => p.v), 300, 110, 6);
  if (!lp) return `<p class="mute">Pas encore d'historique.</p>`;
  const col = lp.up ? "#34d399" : "#fb7185";
  const id = `g${++gradSeq}`;
  const line = lp.pts.map((p) => p.join(",")).join(" ");
  return `<svg class="chart" viewBox="0 0 300 110" preserveAspectRatio="none" role="img" aria-label="évolution du capital">
    <defs><linearGradient id="${id}" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="${col}" stop-opacity=".35"/><stop offset="1" stop-color="${col}" stop-opacity="0"/></linearGradient></defs>
    <polygon fill="url(#${id})" points="0,110 ${line} 300,110"/><polyline fill="none" stroke="${col}" stroke-width="2.2" vector-effect="non-scaling-stroke" points="${line}"/></svg>
    <div class="chart-axis"><span>min ${eur(lp.min)}</span><span>max ${eur(lp.max)}</span></div>`;
}
// PATCH 8 — mises à jour depuis l'iPhone : versions, modifications, installation signée, progression, historique
const MAJ_RES = { reussie: ["ok", "Réussie"], echec_restauree: ["inc", "Échec — version précédente restaurée"], refusee: ["inc", "Refusée"],
  echec_intervention: ["inc", "Échec — intervention requise"], en_cours: ["sim", "En cours"] };
const MAJ_HIST = { ok: "réussie", "echec-retour-auto-ok": "échec, restaurée", "echec-retour-auto-ECHEC": "échec, intervention requise",
  "echec-construction": "construction impossible", "refus-sauvegarde": "sauvegarde impossible", "retour-ok": "retour manuel", "retour-ECHEC": "retour en échec" };
function majCard(m) {
  ui.majEnCours = !!(m && m.en_cours);
  ui.maj = m;
  const head = `<div class="card" id="maj"><div class="card-t">${ICON.server}<span class="grow">Mises à jour</span></div>`;
  if (!m) return `${head}<p class="mute">État des mises à jour indisponible.</p></div>`;
  if (!m.service_installe) return `${head}<p class="mute">${esc(m.note || "Service de mise à jour non installé sur le serveur.")}</p></div>`;
  const i = m.installee || {}, d = m.disponible || {}, der = m.derniere, pr = m.progression || {};
  const v = (x) => x && x.court ? `<b>${esc(x.court)}</b> <span class="mute">${esc((x.date || "").slice(0, 10))}</span>` : "—";
  const res = der && MAJ_RES[der.resultat];
  return `${head}
    <div class="row"><span>Version installée</span><span>${v(i)}</span></div>
    <div class="row"><span>Dernière version approuvée</span><span>${v(d)}</span></div>
    ${d.sujet ? `<p class="reason">${esc(d.sujet)} — publiée le ${esc((d.date || "").replace("T", " à ").slice(0, 19))}</p>` : ""}
    ${m.en_cours ? `<div class="maj-prog"><div class="row"><span>Installation en cours</span><b>${esc(pr.n || 0)}/${esc(pr.sur || 4)}</b></div>
      <div class="bar"><i style="width:${Math.round(100 * (pr.n || 0) / (pr.sur || 4))}%"></i></div><p class="reason">${esc(pr.etape || "")}</p>
      <p class="reason">Les positions restent protégées ; les données ne sont pas effacées. Retour automatique en cas d'échec.</p></div>`
    : d.a_jour ? `<p class="reason">Le serveur est à jour.</p>`
    : `${(d.modifications || []).length ? `<details><summary>${d.modifications.length} modification(s)</summary><ul class="why">${d.modifications.map((x) => `<li><span class="mute">${esc(x.commit)}</span> ${esc(x.sujet)}</li>`).join("")}</ul></details>` : ""}
       <p class="reason ${d.approuvee ? "" : "bad"}">${esc(d.approbation || "")}</p>
       ${d.approuvee && d.commit ? `<button class="btn primary" id="btn-maj" data-commit="${esc(d.commit)}">Installer la mise à jour</button>` : ""}`}
    ${!m.en_cours && m.precedente && m.precedente.commit ? `<button class="btn" id="btn-maj-retour" data-commit="${esc(m.precedente.commit)}">Revenir à la version précédente (${esc(m.precedente.court)})</button>` : ""}
    ${res ? `<div class="row"><span>Dernière demande</span><span class="pill ${res[0]}">${esc(res[1])}</span></div>${der.raison ? `<p class="reason">${esc(der.raison)}</p>` : ""}` : ""}
    ${(m.historique || []).length ? `<details><summary>Historique des mises à jour</summary>${m.historique.slice(0, 10).map((h) => `<div class="row"><span class="mute">${esc(h.date.slice(0, 16).replace("T", " "))}</span><span>${esc(h.de)} → ${esc(h.vers)} · ${esc(MAJ_HIST[h.statut] || h.statut)}</span></div>`).join("")}</details>` : ""}
    <p class="reason">Version vérifiée (branche principale de GitHub et tests réussis), sauvegarde avant installation, trading réel jamais activé par une mise à jour.</p></div>`;
}
// PATCH 10 — période affichée indépendante de l'unité des chandeliers (défaut cohérent : 1 min → 1 h, 15 min → 24 h…)
function perG(u) { const p = ui.posPeriode; return p && periodePossible(p, u) ? p : PERIODE_DEFAUT[u]; }
// PATCH 10 — heure des dernières données réelles (cours et bougies) ; bougie « en cours » = non clôturée
const hms = (t) => new Date(t).toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
function majTexte(g, u, direct) {
  const lu = (g && g.lu_ms && g.lu_ms[u]) || (g && g.ts);
  return `Dernière actualisation : cours ${direct && direct.ms ? hms(direct.ms) : g && g.prix_ms ? hms(g.prix_ms) : "—"} · bougies ${esc(UNITES.find((x) => x[0] === u)[1])} ${lu ? hms(lu) : "—"} (Bitvavo). Bougie en pointillés : en cours de formation, mise à jour avec le dernier cours réel.`;
}
function bougiesPos(u) {
  const bg = ((ui.posData.graphique || {}).bougies || {})[u] || [];
  return fusionDirect(bg, u, ui.posDirect);
}
function niveauxPos() {
  const nv = (ui.posNiveaux || []).filter((l) => l.type !== "prix");
  const px = (ui.posDirect && ui.posDirect.prix) || ((ui.posData || {}).graphique || {}).prix;
  return px ? [...nv, { type: "prix", prix: Number(px), label: "" }] : nv;
}
// V2026.12 — temps réel : un seul flux WebSocket ouvert (graphique affiché), réutilisé tant que marché et unité ne
// changent pas, fermé dès que l'écran ne montre plus de graphique. Sans flux : « différé » (bougies clôturées).
function arreterFlux() { if (ui.flux) { ui.flux.h.fermer(); ui.flux = null; } }
function pastilleDirect() {
  const el = $("#direct-etat"), f = ui.flux;
  if (!el) return;
  const m = f && f.dernier, age = m && m.age_prix_ms !== null && m.age_prix_ms !== undefined ? m.age_prix_ms + (Date.now() - f.recu) : null;
  const vif = f && f.etat !== "hors_ligne" && f.h.vivant() && m && m.disponible && age !== null && age < 30000;
  el.className = `pill ${vif ? "ok" : f && (f.etat === "hors_ligne" || f.etat === "reconnexion") ? "inc" : "sim"}`;
  el.textContent = vif ? `● En direct · ${age < 2000 ? "à l'instant" : `il y a ${Math.round(age / 1000)} s`}`
    : f && f.etat === "session" ? "Session expirée" : f && f.etat === "hors_ligne" ? "Hors ligne · reconnexion automatique"
    : f && f.etat === "reconnexion" ? "Reconnexion…" : "Différé";
}
function suivreDirect(marche, unite, cb, opts = {}) {
  const cle = `${marche}|${unite}|${opts.transactions ? 1 : 0}`;
  if (ui.flux && ui.flux.cle === cle) { ui.flux.cb = cb; ui.flux.opts = opts; return; }
  arreterFlux();
  if (demo) return;
  const f = { cle, cb, opts, dernier: null, recu: 0, etat: "" };
  f.h = fluxDirect(marche, unite, (m) => { f.dernier = m; f.recu = Date.now(); try { f.cb(m); } catch (_) { /* écran changé */ } pastilleDirect(); },
    (e) => { f.etat = e; pastilleDirect(); }, { transactions: !!opts.transactions, depuis: () => (f.opts.depuis ? f.opts.depuis() : 0) });
  ui.flux = f;
}
setInterval(() => { if (document.visibilityState !== "hidden") pastilleDirect(); }, 1000);
// PATCH 18 — COURBES de prix (style « marché ») : 11 périodes, résolution adaptée côté serveur (transactions,
// bougies 1 min… 1 jour), points réels uniquement. Mémoire par marché et période ; marché pas encore téléchargé ->
// nouvelle lecture automatique toutes les 2 s (demande prioritaire), jamais de chargement infini (arrêt après 3 min).
const GCACHE = new Map();
async function chargerGraphique(m, u) {
  const d = await api(`/api/courbe/${encodeURIComponent(m)}?periode=${u}`, { frais: true, delai: 15000 });
  if (d.disponible) { GCACHE.set(`${m}|${u}`, { t: Date.now(), d }); if (GCACHE.size > 40) GCACHE.delete(GCACHE.keys().next().value); }
  return d;
}
let attenteGraphique = null;
function attendreGraphique(m, u, ecran = "graphique") {
  if (attenteGraphique && attenteGraphique.k === `${m}|${u}`) return;
  const debut = Date.now(), k = `${m}|${u}`;
  attenteGraphique = { k };
  const toujours = () => tab === ecran && (ecran === "graphique" ? ui.gMk === m && (ui.gPer || "24h") === u : ui.pos === m && (ui.posPer || "24h") === u);
  const tour = async () => {
    if (!attenteGraphique || attenteGraphique.k !== k || !toujours()) { if (attenteGraphique && attenteGraphique.k === k) attenteGraphique = null; return; }
    const ecoule = Math.round((Date.now() - debut) / 1000);
    if (ecoule > 180) { attenteGraphique = null; const a = $("#g-attente"); if (a) a.textContent = "Historique toujours indisponible après 3 minutes : le service des graphiques ne répond pas. Voir Réglages › Diagnostic."; return; }
    try {
      const d = visible() ? await chargerGraphique(m, u) : null;
      if (d && d.disponible) { attenteGraphique = null; if (toujours()) render(); return; }
      const a = $("#g-attente"); if (a) a.textContent = `En attente du téléchargement prioritaire depuis ${ecoule} s…`;
    } catch (_) { /* réseau : on réessaie */ }
    setTimeout(tour, 2000);
  };
  setTimeout(tour, 2000);
}
// courbe en mémoire (affichage immédiat) puis relue en arrière-plan si elle a plus de 15 s
async function courbeDe(m, u) {
  const c = GCACHE.get(`${m}|${u}`);
  if (c && Date.now() - c.t < 600000) {
    if (Date.now() - c.t > 15000) setTimeout(() => chargerGraphique(m, u).then((d) => { if (d.disponible && ui.courbe && ui.courbe.cle === `${m}|${u}`) ui.courbe.recharger(d); }).catch(() => {}), 0);
    return c.d;
  }
  return chargerGraphique(m, u);
}
const signe = (v) => (v > 0 ? "+" : v < 0 ? "−" : "");
const dureeTexte = (ms) => (ms < 36e5 ? `${Math.max(1, Math.round(ms / 6e4))} min` : ms < 1728e5 ? `${Math.round(ms / 36e5)} h` : `${Math.round(ms / 864e5)} j`);
function varTexte(base, der) {
  if (!(base > 0) || !(der > 0)) return { cls: "", txt: "—" };
  const e = der - base, pc = (der / base - 1) * 100;
  // écart en euros : même précision que le prix (2 décimales au-delà de 1 €, davantage pour les très petits prix)
  const dec = der >= 1 ? 2 : decimales(der);
  const ee = Math.abs(e).toLocaleString("fr-FR", { minimumFractionDigits: Math.min(2, dec), maximumFractionDigits: dec }) + " €";
  return { cls: e >= 0 ? "up" : "down", txt: `${e >= 0 ? "▲" : "▼"} ${Math.abs(pc).toLocaleString("fr-FR", { minimumFractionDigits: 2, maximumFractionDigits: 2 })} % · ${signe(e)}${ee}` };
}
// En-tête (gros prix, variation sur la période en € et %), sélecteur des 11 périodes, courbe, état du flux
function htmlCourbe(px, d, u, petit = false) {
  const v = d && d.disponible ? varTexte(d.base, d.dernier) : { cls: "", txt: "" };
  return `<div class="cr-tete${petit ? " petit" : ""}"><b class="cr-prix" id="${px}-prix">${d && d.disponible ? prixFmt(d.dernier) : "—"}</b>
      <span class="cr-var ${v.cls}" id="${px}-var">${esc(v.txt)}</span></div>
    <div class="cr-etat"><span class="pill sim" id="direct-etat">Différé</span><span class="mute" id="${px}-maj">${d && d.disponible ? `Dernière donnée : ${hms(d.dernier_ms)}` : ""}</span></div>
    ${d && d.disponible && d.en_retard ? `<p class="reason bad">⚠ Données en retard de ${esc(dureeTexte(d.retard_ms))} : la dernière donnée n'est PAS le cours actuel. Actualisation demandée au service des graphiques.</p>` : ""}
    <div class="cr-barre"><div class="segments" role="tablist" aria-label="Période affichée">${PERIODES_COURBE.map(([k, l]) => `<button type="button" role="tab" aria-selected="${k === u}" class="${k === u ? "on" : ""}" data-gper="${k}">${l}</button>`).join("")}</div>
      ${d && d.disponible ? `<button type="button" class="icon-btn cr-fs" id="${px}-fs" aria-label="Plein écran">⤢</button>` : ""}</div>
    ${d && d.disponible ? `<div class="cr-wrap" id="${px}-chart-wrap"><canvas id="${px}-chart" aria-label="courbe du prix"></canvas>
        <button type="button" class="fs-close" id="${px}-fs-x" aria-label="Quitter le plein écran">✕</button></div>
      <div class="pos-tip" id="${px}-tip">Glissez le doigt sur la courbe pour lire le prix exact et l'heure.</div>
      <p class="mute cr-res">${d.couverture_complete ? "" : `Données disponibles depuis ${esc(dateHeure(d.debut_donnees_ms))} seulement. `}Résolution : ${esc(d.resolution_libelle)}${d.trace === "escalier" ? " (en escalier : le prix reste celui de la dernière transaction jusqu'à la suivante)" : ""}${d.resolution === "transactions" && !d.transactions ? " — suivi transaction par transaction en cours de démarrage" : ""}.</p>`
    : `<div class="card empty" aria-busy="true"><p>${esc((d && d.note) || "Chargement de l'historique…")} Le graphique s'affichera automatiquement dès réception.</p>
        <p class="mute" id="g-attente">Vérification toutes les 2 secondes.</p><button class="btn ghost" id="g-relire">Vérifier maintenant</button></div>`}`;
}
// Liaison : courbe + flux en direct (transactions ou bougies clôturées + dernier prix), fenêtre glissante,
// « Dernière donnée » à la seconde. Un seul flux WebSocket par écran (partagé, fermé quand l'écran change).
// PATCH 23 — marqueurs des exécutions réelles (achat vert, vente rouge) : chargés une fois par marché, en arrière-plan
function marqueursDe(m) {
  const c = (ui.marq || {})[m];
  if (c === undefined) {
    ui.marq = ui.marq || {}; ui.marq[m] = null;
    api(`/api/marqueurs/${encodeURIComponent(m)}`).then((r) => {
      ui.marq[m] = r.marqueurs || [];
      if (ui.marq[m].length && ui.courbe && ui.courbe.cle && ui.courbe.cle.startsWith(`${m}|`)) { dernierHtml = ""; render(); }
    }).catch(() => { ui.marq[m] = []; });
    return [];
  }
  return c || [];
}
function marqueurProche(l, t, tol) {
  let best = null;
  for (const x of l || []) { const d = Math.abs(x.t - t); if (d <= tol && (!best || d < Math.abs(best.t - t))) best = x; }
  return best;
}
function marqueurTexte(x) {
  const achat = x.sens === "achat";
  const res = x.resultat_eur !== null && x.resultat_eur !== undefined ? ` · résultat <span class="${cls(x.resultat_eur)}">${eur(x.resultat_eur)}${x.rendement !== null && x.rendement !== undefined ? ` (${spct(x.rendement)})` : ""}</span>` : "";
  return `<span class="${achat ? "good" : "bad"}">${achat ? "▲ Achat" : "▼ Vente"}</span> ${prixFmt(x.prix)} · ${esc(dateHeure(x.t))} · ${esc(nomStrategie(x.strategie))}${res}`;
}
function lierCourbe(px, m, u, d, niveaux, ecran) {
  if (ui.courbe) { ui.courbe.h.detruire(); ui.courbe = null; }
  document.querySelectorAll("[data-gper]").forEach((b) => { b.onclick = () => {
    if (ecran === "graphique") ui.gPer = b.dataset.gper; else ui.posPer = b.dataset.gper;
    document.querySelectorAll("[data-gper]").forEach((x) => { x.classList.toggle("on", x === b); x.setAttribute("aria-selected", String(x === b)); });
    render();
  }; });
  const rl = $("#g-relire"); if (rl) rl.onclick = () => { attenteGraphique = null; GCACHE.delete(`${m}|${u}`); render({ frais: true }); };
  const seg = document.querySelector(".segments"), on = seg && seg.querySelector(".on");
  if (on) seg.scrollLeft = on.offsetLeft - seg.clientWidth / 2 + on.offsetWidth / 2;   // période choisie toujours visible
  const cv = $(`#${px}-chart`);
  if (!cv || !d || !d.disponible) return;
  const tip = $(`#${px}-tip`), duree = DUREE_PERIODE[u];
  const etat = { pts: d.points.map((p) => [Number(p[0]), Number(p[1])]), queue: d.queue, dernierTx: d.points.length ? d.points[d.points.length - 1][0] : 0, recu: d.dernier_ms || 0 };
  const debut = () => (duree ? Date.now() - duree : d.debut_ms);
  const vue = () => ({ points: duree ? fenetre(etat.pts, debut()) : etat.pts, queue: etat.queue, debut: debut(), fin: duree ? Date.now() : Math.max(Date.now(), d.fin_ms), trace: d.trace, niveaux, marqueurs: marqueursDe(m),
    prolonger: d.trace === "escalier" && !!(ui.flux && ui.flux.h.vivant() && ui.flux.etat !== "hors_ligne") });
  const h = courbePrix(cv, vue(), { prixFmt, heureFmt: (t) => (duree && duree <= 9e5 ? hms(t) : dateHeure(t)),
    lecture: (p) => {
      if (p) { const v = varTexte(vue().points[0][1], p[1]); const v0 = vue(), mq = marqueurProche(v0.marqueurs, p[0], (v0.fin - v0.debut) * 0.015);
        tip.innerHTML = `<b>${prixFmt(p[1])}</b> · ${esc(duree && duree <= 9e5 ? hms(p[0]) : dateHeure(p[0]))} · <span class="${v.cls}">${esc(v.txt)}</span>${mq ? `<br>${marqueurTexte(mq)}` : ""}`; }
      else tip.textContent = "Glissez le doigt sur la courbe pour lire le prix exact et l'heure.";
    } });
  const entete = () => {
    const v0 = vue(), pts = v0.points; if (!pts.length) return;
    const der = etat.queue && etat.queue[0] >= pts[pts.length - 1][0] ? etat.queue[1] : pts[pts.length - 1][1];
    const el = $(`#${px}-prix`); if (el) el.textContent = prixFmt(der);
    const v = varTexte(pts[0][1], der), ev = $(`#${px}-var`); if (ev) { ev.className = `cr-var ${v.cls}`; ev.textContent = v.txt; }
    const mj = $(`#${px}-maj`); if (mj) mj.textContent = `Dernière donnée : ${hms(etat.recu)}`;
  };
  const cle = `${m}|${u}`;
  ui.courbe = { cle, h, recharger(nd) { if (ui.courbe && ui.courbe.cle === cle && nd.disponible) { etat.pts = nd.points; etat.queue = nd.queue; etat.recu = Math.max(etat.recu, nd.dernier_ms || 0); h.maj(vue()); entete(); } } };
  // temps réel : chaque transaction (périodes 1 à 15 min) ou chaque bougie clôturée + dernier prix échangé
  const tx = d.resolution === "transactions";
  suivreDirect(m, d.unite_direct, (msg) => {
    if (!msg.disponible || !ui.courbe || ui.courbe.cle !== cle) return;
    if (tx && (msg.transactions || []).length) {
      etat.pts = fusionTransactions(etat.pts, msg.transactions);
      etat.dernierTx = etat.pts[etat.pts.length - 1][0]; etat.recu = Math.max(etat.recu, etat.dernierTx);
    } else if (!tx && (msg.bougies || []).length) etat.pts = fusionBougies(etat.pts, msg.bougies, d.pas_ms, Date.now());
    if (msg.prix > 0 && msg.prix_ms) { etat.queue = [msg.prix_ms, Number(msg.prix)]; etat.recu = Math.max(etat.recu, msg.prix_ms); }
    if (duree && etat.pts.length > 6000) etat.pts = fenetre(etat.pts, debut());
    GCACHE.set(cle, { t: Date.now(), d: { ...d, points: etat.pts, queue: etat.queue, dernier_ms: etat.recu } });
    h.maj(vue()); entete();
  }, { transactions: tx, depuis: () => etat.dernierTx });
  // la fenêtre glisse même sans nouvelle donnée (aucun point ajouté : la courbe s'arrête à la dernière donnée reçue)
  const pas = duree && duree <= 9e5 ? 1000 : 10000;
  const minuteur = setInterval(() => { if (!ui.courbe || ui.courbe.cle !== cle || !document.body.contains(cv)) { clearInterval(minuteur); return; } if (visible()) { h.maj(vue()); entete(); } }, pas);
  const w = $(`#${px}-chart-wrap`), fs = $(`#${px}-fs`), fx = $(`#${px}-fs-x`);
  const plein = (on) => { w.classList.toggle("fs", on); document.body.classList.toggle("no-scroll", on); h.dessiner(); };
  if (fs) fs.onclick = () => plein(!w.classList.contains("fs"));
  if (fx) fx.onclick = () => plein(false);
}
// PATCH 18 — liaison de la page « graphique » d'un marché (courbe + supports / résistances en option)
function niveauxSR() {
  const n = ui.gSR && ui.gSR.marche === ui.gMk ? ui.gSR.niveaux || {} : null;
  if (!n || !ui.gSRon) return [];
  return [...(n.supports || []).map((x) => ({ prix: Number(x.prix), libelle: "Support", couleur: "#0ea5e9" })),
    ...(n.resistances || []).map((x) => ({ prix: Number(x.prix), libelle: "Résistance", couleur: "#f59e0b" }))];
}
// PATCH 23 — simulation Monte-Carlo (INFORMATIVE : jamais utilisée par le moteur), calculée à la demande
function mcCarte(m, strat) {
  const st = (ui.mc || {})[m];
  const tete = `<div class="card-t">${ICON.layers}<span class="grow"><b>Simulation Monte-Carlo</b> <span class="pill sim">informative</span></span></div>`;
  if (!st || st.etat === "attente") return `<div class="card mc" id="mc-card">${tete}
    <p class="mute">2 000 trajectoires possibles du prix, recollées par blocs à partir des 60 derniers jours réels (bougies 15 min). Objectif et stop de la stratégie « ${esc(nomStrategie(strat))} ».</p>
    <button type="button" class="btn ghost" id="mc-go" data-mc="${esc(m)}" data-mcs="${esc(strat)}" ${st ? "disabled" : ""}>${st ? "⏳ Calcul en cours…" : "Lancer la simulation"}</button></div>`;
  const d = st.d;
  if (!d || !d.disponible) return `<div class="card mc" id="mc-card">${tete}<p class="mute">Simulation indisponible : ${esc((d && d.raison) || st.erreur || "données insuffisantes")}.</p></div>`;
  const W = 320, H = 150, tr = d.traces || [];
  const tous = tr.flatMap((x) => x.points);
  const lo = Math.min(d.stop_relatif, ...tous), hi = Math.max(d.objectif_relatif, ...tous), n = Math.max(1, ...tr.map((x) => x.points.length)) - 1;
  const y = (v) => (H - 6 - ((v - lo) / ((hi - lo) || 1)) * (H - 12)).toFixed(1), x = (i) => ((i / n) * W).toFixed(1);
  const coul = { vert: "var(--good)", rouge: "var(--bad)", bleu: "#4a8bdf" };
  const svg = `<svg class="mc-svg" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" role="img" aria-label="Échantillon de ${tr.length} trajectoires simulées sur 24 h">
    ${tr.map((t) => `<polyline fill="none" stroke="${coul[t.issue]}" stroke-opacity=".45" stroke-width="1" points="${t.points.map((v, i) => `${x(i)},${y(v)}`).join(" ")}"/>`).join("")}
    <line x1="0" x2="${W}" y1="${y(d.objectif_relatif)}" y2="${y(d.objectif_relatif)}" stroke="var(--good)" stroke-dasharray="4 3"/>
    <line x1="0" x2="${W}" y1="${y(d.stop_relatif)}" y2="${y(d.stop_relatif)}" stroke="var(--bad)" stroke-dasharray="4 3"/>
    <line x1="0" x2="${W}" y1="${y(0)}" y2="${y(0)}" stroke="currentColor" stroke-opacity=".3"/></svg>`;
  const p = (v) => `${(v * 100).toFixed(1).replace(".", ",")} %`;
  const lignes = Object.entries(d.horizons || {}).map(([h, v]) => `<div class="mc-row"><span>${esc(h)}</span>
    <span class="mc-barre" aria-hidden="true"><i style="width:${(v.vert * 100).toFixed(1)}%;background:var(--good)"></i><i style="width:${(v.rouge * 100).toFixed(1)}%;background:var(--bad)"></i><i style="width:${(v.bleu * 100).toFixed(1)}%;background:#4a8bdf"></i></span>
    <b class="good">${p(v.vert)}</b><b class="bad">${p(v.rouge)}</b><b style="color:#4a8bdf">${p(v.bleu)}</b></div>`).join("");
  return `<div class="card mc" id="mc-card">${tete}
    <p class="mute">${esc(d.trajectoires)} trajectoires · ${esc(d.methode)} · objectif ${p(d.objectif_relatif)} (net de frais) · stop ${p(d.stop_relatif)} · calculé ${esc(paris(Date.parse(d.calcule_a) || Date.now()))}</p>
    ${svg}<p class="mute">Échantillon de ${tr.length} trajectoires sur 24 h : <b class="good">vert</b> = objectif atteint en premier, <b class="bad">rouge</b> = stop atteint en premier, <b style="color:#4a8bdf">bleu</b> = ni l'un ni l'autre.</p>
    <div class="mc-row mc-tete"><span>Horizon</span><span></span><b class="good">Objectif</b><b class="bad">Stop</b><b style="color:#4a8bdf">Aucun</b></div>${lignes}
    <details><summary>Limites du modèle (à lire)</summary><ul class="why">${(d.limites || []).map((l) => `<li>${esc(l)}</li>`).join("")}</ul></details>
    <p class="reason">Ces pourcentages ne sont pas des probabilités démontrées et ne déclenchent aucun achat ni aucune vente.</p></div>`;
}
function bindMc() {
  const b = $("#mc-go"); if (!b) return;
  b.onclick = () => {
    const m = b.dataset.mc, s = b.dataset.mcs;
    ui.mc = ui.mc || {}; ui.mc[m] = { etat: "attente" }; dernierHtml = ""; render();
    api(`/api/montecarlo/${encodeURIComponent(m)}?strategie=${encodeURIComponent(s)}`)
      .then((d) => { ui.mc[m] = { etat: "ok", d }; }).catch((e) => { ui.mc[m] = { etat: "ok", d: null, erreur: e.message }; })
      .finally(() => { dernierHtml = ""; render(); });
  };
}
// PATCH 23 — une carte par stratégie, reconstituée du journal réel (lecture seule)
function stratCartes(a) {
  if (!a || !a.strategies) return `<div class="card" id="strat-activite"><p class="mute">Activité par stratégie momentanément indisponible.</p></div>`;
  const dec = (d, lib) => d ? `<p class="raison"><b>${lib}</b> ${esc(paris(d.ts))} · ${esc(d.marche)} · ${esc(d.action)}${d.acceptee ? "" : " (refusé)"}${d.raisons && d.raisons.length ? ` — ${esc(d.raisons.slice(0, 2).join(" ; "))}` : ""}</p>` : "";
  const carte = (s) => `<div class="card strat-c"><div class="card-t"><span class="grow"><b>${esc(s.libelle && s.libelle !== s.nom ? s.libelle : nomStrategie(s.nom))}</b></span><span class="pill ${s.etat === "active" ? "ok" : "sim"}">${esc(s.etat)}</span></div>
    <div class="row"><span>Cryptos surveillées</span><b>${esc(s.marches_surveilles ?? "—")}</b></div>
    <div class="row"><span>Positions ouvertes</span><b>${s.positions_ouvertes.length ? esc(s.positions_ouvertes.join(", ")) : "aucune"}</b></div>
    <div class="row"><span>Achats / ventes</span><b>${esc(s.achats)} / ${esc(s.ventes)}</b></div>
    <div class="row"><span>Résultat réalisé (après frais)</span><b class="${cls(s.resultat_realise_eur)}">${eur(s.resultat_realise_eur)}</b></div>
    <div class="row"><span>Taux de réussite</span><b>${s.taux_reussite === null ? "—" : `${Math.round(s.taux_reussite * 100)} % (${esc(s.positions_cloturees)} clôturées)`}</b></div>
    ${dec(s.dernier_signal, "Dernier signal :")}${dec(s.dernier_achat, "Dernier achat :")}${dec(s.dernier_refus, "Dernier non-achat :")}${dec(s.derniere_vente, "Dernière vente :")}
    ${!s.dernier_signal && s.etat !== "active" ? `<p class="raison">Désactivée : évaluée au laboratoire seulement, jamais activée sans validation et autorisation.</p>` : ""}</div>`;
  const actives = a.strategies.filter((s) => s.etat === "active"), autres = a.strategies.filter((s) => s.etat !== "active");
  return `<div class="card" id="strat-activite"><div class="card-t">${ICON.robot}<span class="grow"><b>Activité par stratégie</b></span></div>
    <p class="mute">${esc(a.note || "")}</p><div class="strat-grid">${actives.map(carte).join("")}</div>
    <details><summary class="mute">Stratégies du laboratoire (${autres.length})</summary><div class="strat-grid">${autres.map(carte).join("")}</div></details></div>`;
}
// PATCH 28 — prochaine analyse : une heure prévisionnelle DÉPASSÉE n'est plus affichée comme à venir. Tant que le
// moteur reste dans sa marge (3 intervalles), le cycle est « en cours » ; au-delà, le retard RÉEL est affiché.
function prochaineAnalyse(h, maintenant = Date.now()) {
  const hm = (t) => new Date(t).toLocaleTimeString("fr-FR", { timeZone: "Europe/Paris", hour: "2-digit", minute: "2-digit", second: "2-digit" });
  if (!h || !h.prochaine_analyse_ms) return `<span>non déterminable</span>`;
  if (maintenant < h.prochaine_analyse_ms) return `<span>vers ${hm(h.prochaine_analyse_ms)}</span>`;
  const limite = h.retard_si_apres_ms || (h.prochaine_analyse_ms + 120000);
  if (maintenant <= limite) return `<span>en cours (prévue vers ${hm(h.prochaine_analyse_ms)})</span>`;
  const min = Math.round((maintenant - (h.derniere_analyse_ms || h.prochaine_analyse_ms)) / 60000);
  return `<b class="bad">en retard : dernière analyse il y a ${min} min</b>`;
}
// PATCH 29 — stratégie événementielle : l'explication suit le mode CHOISI, et le mode réellement APPLIQUÉ par le moteur
// est affiché à part (avant : le texte « Observation » restait affiché après le choix de « Simulation »)
const MODES_EV = {
  observation: "Observation : décisions et exécutions VIRTUELLES au carnet réel. Rien n'est acheté, aucun euro fictif n'est engagé.",
  simulation: "Simulation : les opportunités retenues sont achetées dans le portefeuille FICTIF, sur le budget isolé ci-dessous.",
  arret: "Arrêt : la stratégie n'analyse plus et ne prend aucune décision.",
};
function modeEvenementiel(choisi, applique) {
  const c = choisi || "observation";
  const etiquette = { observation: "Observation", simulation: "Simulation", arret: "Arrêt" };
  const ecart = applique && applique !== c
    ? `<p class="bad">Le moteur applique encore le mode « ${esc(etiquette[applique] || applique)} » : changement en attente de confirmation.</p>`
    : applique ? `<p class="mute">Mode appliqué par le moteur : ${esc(etiquette[applique] || applique)}.</p>` : "";
  return `<p class="reason">${esc(MODES_EV[c] || c)} Le mode réel n'est pas disponible pour cette stratégie (validation statistique et autorisation requises).</p>${ecart}`;
}

// PATCH 29 — exploration contrôlée (simulation) : état, règles et bilan après frais
function explorationCarte(x) {
  if (!x) return "";
  const rg = x.regles || {}, b = x.bilan || {};
  return `<div class="card" id="exploration"><div class="card-t">${ICON.flask}<span class="grow">Exploration contrôlée (simulation)</span><b class="${x.actif ? "warn" : "mute"}">${x.actif ? "active" : "désactivée"}</b></div>
    <p class="reason">Achats FICTIFS de ${esc(rg.montant_min_eur || 5)} à ${esc(rg.montant_max_eur || 10)} € sur des signaux refusés uniquement parce que le seuil statistique n'est pas atteint (espérance passée positive sur ${esc(rg.n_min_cycles || 20)} cycles au moins). Budget ${esc(rg.budget_eur || 50)} €, ${esc(rg.positions_max || 3)} positions expérimentales au plus, stop à chaque achat. Seuil du moteur principal inchangé. Trading réel : désactivé.</p>
    <div class="row"><span>Positions · clôturées · ouvertes</span><b>${esc(b.positions ?? 0)} · ${esc(b.cloturees ?? 0)} · ${esc(b.ouvertes ?? 0)}</b></div>
    <div class="row"><span>Gagnantes · résultat net après frais</span><b class="${cls(b.resultat_net_eur)}">${esc(b.gagnantes ?? 0)} · ${eur(b.resultat_net_eur ?? 0)}</b></div>
    <p class="mute">${esc(b.conclusion || "")}</p>
    ${x.actif ? `<button class="btn ghost" id="btn-xpl-off">Arrêter l'exploration</button>` : `<button class="btn" id="btn-xpl-on">Activer l'exploration (simulation)</button>`}</div>`;
}

// PATCH 29 — apprentissage des décisions : évolution réelle après 1, 5, 15, 30 et 60 min, après frais
function journalDecisionsCarte(j) {
  if (!j) return "";
  const c = j.cumul || {};
  const hs = j.horizons_min || [1, 5, 15, 30, 60];
  const MOT = { achat: "Achats acceptés", historique_insuffisant: "Refus : historique insuffisant", rentabilite: "Refus : espérance négative", seuil_statistique: "Refus : seuil statistique non atteint", signal_obsolete: "Refus : signal obsolète", non_renouvele: "Refus : signal non renouvelé" };
  const ligne = (cle, lib) => { const x = c[cle]; if (!x || !x.n) return ""; return `<div class="row" style="border:0;padding-bottom:0"><span><b>${esc(lib)}</b></span><span>${esc(x.n)} décisions${x.non_evaluables ? ` · ${esc(x.non_evaluables)} non évaluables` : ""}</span></div>
    <div class="row sub"><span>Net moyen après frais</span><span>${hs.map((h) => { const v = (x.horizons || {})[String(h)]; return v && v.n ? `${h} min ${spct(v.net_moyen)}` : `${h} min —`; }).join(" · ")}</span></div>
    <div class="row sub"><span>Qualité entrée · sortie à 60 min (0 à 1)</span><span>${x.score_entree_moyen ?? "—"} · ${x.score_sortie_60_moyen ?? "—"}</span></div>`; };
  const motifs = Object.keys(c).filter((k) => k.includes(":")).map((k) => k.split(":")[1]);
  const lignes = [ligne("acceptee:achat", MOT.achat), ...[...new Set(motifs)].filter((m) => m !== "achat").map((m) => ligne(`refusee:${m}`, MOT[m] || `Refus : ${m}`))].join("");
  return `<div class="card" id="journal-decisions"><div class="card-t">${ICON.flask}<span class="grow">Apprentissage des décisions</span><span class="pill neutral">observation</span></div>
    <p class="reason">Pour chaque opportunité acceptée ou refusée : prix d'entrée exécutable, raison exacte, prix vendable après 1, 5, 15, 30 et 60 min, résultat après frais, qualité du point d'entrée et du point de sortie. ${esc(j.en_cours ?? 0)} décision(s) en cours de suivi.</p>
    ${lignes || `<p class="mute">Aucune décision complète pour l'instant (il faut 60 minutes de suivi).</p>`}
    <p class="mute">${esc(j.note || "")}</p></div>`;
}

// PATCH 23 — opportunités manquées (observation) et apprentissage par stratégie × condition de marché
function manqueesCarte(j) {
  const tete = `<div class="card-t">${ICON.search}<span class="grow"><b>Opportunités manquées</b> <span class="pill sim">observation</span></span></div>`;
  if (!j || !j.disponible) return `<div class="card" id="manquees">${tete}<p class="mute">${esc((j && j.raison) || "Journal momentanément indisponible.")}</p></div>`;
  const pc = (j.par_cause || []).map((c) => `<div class="row"><span>${esc(c.libelle)}</span><b>${esc(c.total)} · <span class="good">${esc(c.hausses_reelles)} hausses</span> · <span class="mute">${esc(c.fausses_alertes)} fausses</span></b></div>`).join("");
  const der = (j.dernieres || []).slice(0, 12).map((e) => `<div class="row"><span>${esc(dateHeure(e.t))} · ${esc(e.marche)}</span><span>${esc(e.issue || "en suivi")}${e.controles && e.controles["60"] !== undefined ? ` (${spct(e.controles["60"])} à 1 h)` : ""} · ${esc((CAUSES_M[e.cause] || e.cause))}</span></div>`).join("");
  // PATCH 28 : deux périmètres distincts, jamais mélangés (cumul depuis l'origine / 300 dernières entrées)
  const cu = j.cumul || { classees: j.classees, manquees: j.manquees, erreurs_probables: j.erreurs_probables };
  const fe = j.fenetre || null;
  const cf = (j.contrefactuel || {});
  const sj = (a) => ((a || {}).sorties || {}).horizon_240 || {};
  const cfLigne = (lib, a) => { const x = sj(a); return x.n ? `<div class="row"><span>${esc(lib)}</span><b>${esc(x.gagnants)}/${esc(x.n)} gagnants · ${spct(x.net_moyen)} en moyenne</b></div>
    <div class="row sub"><span>stops touchés · hasard (p)</span><span>${esc(x.stops_touches)} · ${x.p_hasard_part_gagnants ?? "—"}</span></div>` : ""; };
  const cfPar = Object.entries(cf.par_cause || {}).map(([k, a]) => cfLigne(CAUSES_M[k] || k, a)).join("");
  return `<div class="card" id="manquees">${tete}
    <h3>Depuis l'origine (cumul)</h3>
    <div class="row"><span>Mouvements haussiers en suivi / classés</span><b>${esc(j.en_suivi)} / ${esc(cu.classees)}</b></div>
    <div class="row"><span>Hausses réelles non achetées</span><b>${esc(cu.manquees)}</b></div>
    <div class="row"><span>dont erreurs probables (retard, données, latence)</span><b class="${cu.erreurs_probables ? "bad" : ""}">${esc(cu.erreurs_probables)}</b></div>
    ${pc ? `<h3>Par cause (cumul)</h3>${pc}` : ""}
    ${fe ? `<h3>${esc(fe.capacite || 300)} dernières entrées conservées</h3>
    <div class="row"><span>Classées · hausses réelles non achetées</span><b>${esc(fe.classees)} · ${esc(fe.manquees)}</b></div>
    <div class="row"><span>dont erreurs probables · latence excessive</span><b>${esc(fe.erreurs_probables)} · ${esc(fe.latence_excessive)}</b></div>` : ""}
    ${sj(cf.garde_toutes).n ? `<h3>Refus de la garde : rentabilité contrefactuelle (240 min, stop, frais, écart, glissement)</h3>
    ${cfLigne("Tous les refus de la garde", cf.garde_toutes)}${cfPar}<p class="mute">${esc((cf.garde_toutes || {}).conclusion || "")}</p>` : ""}
    ${der ? `<details><summary class="mute">Derniers mouvements</summary>${der}</details>` : ""}
    <p class="reason">${esc(j.note || "")}</p></div>`;
}
const CAUSES_M = { capture: "acheté", tardif: "signal tardif", aucun_signal: "aucun signal", garde: "garde statistique (avant PATCH 28)",
  garde_historique: "garde : historique insuffisant", garde_esperance: "garde : espérance négative", garde_seuil: "garde : seuil statistique non atteint", risque: "protection de risque",
  capital: "capital ou minimum", donnees: "données manquantes", latence: "latence", autre_position: "position existante", non_eligible: "non éligible", autre: "autre" };
function apprentissageCarte(a) {
  const tete = `<div class="card-t">${ICON.robot}<span class="grow"><b>Apprentissage par condition de marché</b></span></div>`;
  if (!a) return `<div class="card" id="apprentissage">${tete}<p class="mute">Apprentissage momentanément indisponible.</p></div>`;
  const lig = (a.par_strategie_et_regime || []).map((x) => `<div class="row"><span>${esc(nomStrategie(x.strategie))} · ${esc(x.regime)}</span><b>${esc(x.positions)} pos. · <span class="${cls(x.resultat_eur)}">${eur(x.resultat_eur)}</span> · ${Math.round(x.taux_reussite * 100)} %${x.echantillon_suffisant ? "" : " <span class=\"mute\">(trop peu)</span>"}</b></div>`).join("");
  const pos = (l) => l.map((x) => `<div class="row"><span>${esc(x.marche)} · ${esc(nomStrategie(x.strategie))} · ${esc(x.regime)}</span><b class="${cls(x.resultat_eur)}">${eur(x.resultat_eur)}</b></div>`).join("");
  return `<div class="card" id="apprentissage">${tete}
    <div class="row"><span>Positions clôturées analysées</span><b>${esc(a.positions_cloturees)}</b></div>
    ${lig || `<p class="mute">Aucune position clôturée pour l'instant.</p>`}
    ${(a.meilleures || []).length ? `<details><summary class="mute">Meilleures et pires positions</summary><h3>Meilleures</h3>${pos(a.meilleures)}<h3>Pires</h3>${pos(a.pires)}</details>` : ""}
    <p class="reason">${esc(a.note || "")}</p></div>`;
}
function bindGraphiqueMarche() {
  if (!$("#g-page")) return;
  const m = ui.gMk, u = ui.gPer || "24h", d = ui.gData;
  const sr = $("#g-sr"); if (sr) sr.onclick = () => { ui.gSRon = !ui.gSRon; dernierHtml = ""; render(); };
  lierCourbe("g", m, u, d, niveauxSR(), "graphique");
}
function bindPosition() {
  document.querySelectorAll("[data-pos]").forEach((b) => { b.onclick = () => {
    ui.pos = b.dataset.pos; ui.posTab = "graphique"; ui.posDirect = null; ui.posVue = null; if (tab !== "position") ui.posBack = tab; go("position");
  }; });
  const back = $("#pos-back"); if (back) back.onclick = () => go(ui.posBack || "accueil");
  document.querySelectorAll("[data-ptab]").forEach((b) => { b.onclick = () => { ui.posTab = b.dataset.ptab; render(); }; });
  document.querySelectorAll("[data-unite]").forEach((b) => { b.onclick = () => { ui.posUnite = b.dataset.unite; ui.posVue = null; render(); }; });
  document.querySelectorAll("[data-periode-g]").forEach((b) => { b.onclick = () => { ui.posPeriode = b.dataset.periodeG; ui.posVue = null; render(); }; });
  ui.posChart = null;
  if (tab !== "position" || !$("[data-gper]")) return;
  const NIV = { entree: "#3b82f6", stop: "#ef4444", stat: "#22c55e", tp: "#22c55e" };
  const niveaux = (ui.posNiveaux || []).filter((l) => l.type !== "prix" && Number(l.prix) > 0).map((l) => ({ prix: Number(l.prix), libelle: l.label, couleur: NIV[l.type] || "#94a3b8" }));
  lierCourbe("p", ui.pos, ui.posPer || "24h", ui.posCourbe, niveaux, "position");
}
// cours en direct toutes les 10 s (requête légère), bougies toutes les 60 s : graphique MIS À JOUR, jamais réinitialisé
async function rafraichirPosition(complet) {
  if (tab !== "position" || !ui.pos || !$("#sheet").hidden) return;
  if (!complet && ui.flux && ui.flux.h.vivant()) return;   // V2026.12 : le WebSocket pousse déjà le cours
  try {
    const p = await api(`/api/positions/${encodeURIComponent(ui.pos)}/prix`, { frais: true });
    if (p && p.direct) ui.posDirect = p.direct;
    if (complet) ui.posData = await api(`/api/positions/${encodeURIComponent(ui.pos)}`, { frais: true });
  } catch (_) { return; }
  const u = ui.posUnite || "15m";
  if ($("#p-chart")) return;                                  // PATCH 18 : la courbe est mise à jour par le flux en direct
  if (ui.posChart && $("#pos-chart")) {
    ui.posChart.maj(bougiesPos(u), niveauxPos());
    const el = $("#pos-prix"); if (el && ui.posDirect) el.textContent = prixFmt(ui.posDirect.prix);
    const mj = $("#pos-maj"); if (mj) mj.innerHTML = majTexte(ui.posData.graphique, u, ui.posDirect);
  } else if (complet) render();
}
// PATCH 14.2 — installation (ou retour arrière) : version et modifications présentées, puis UNE validation Face ID
// (clé d'accès) liée à l'action et au commit exacts ; l'ancienne méthode (mot de passe + code + phrase) reste en secours.
// Le succès n'est affiché qu'après vérification effective par l'agent du serveur (résultat de CETTE demande).
async function clesActives() {
  if (demo) return { disponible: false, cles: [] };
  try { const r = await api("/api/passkeys", { frais: true }); return { ...r, cles: (r.cles || []).filter((c) => !c.revoquee_ms) }; }
  catch (_) { return { disponible: false, cles: [] }; }
}
async function avecFaceId(champs) {
  const d = await api("/api/passkeys/defi", { frais: true });
  if (!(d.cles || []).length) throw new Error("aucune clé d'accès active : configurez Face ID dans Réglages › Sécurité et Face ID");
  return autoriser(champs, d);
}
function suivreMaj(id, commit, retour) {
  // relit l'état de l'agent toutes les 3 s ; tolère le redémarrage du serveur (erreurs réseau, API indisponible)
  let n = 0, coupures = 0;
  const vue = (html) => { if (!$("#sheet").hidden && $("#maj-suivi")) $("#maj-suivi").innerHTML = html; };
  sheet(`<h2>${retour ? "Retour à la version" : "Installation de la version"} ${esc(commit.slice(0, 12))}</h2><div id="maj-suivi"><p class="attente" aria-busy="true">⏳ Demande transmise : en attente de l'agent du serveur (moins d'une minute)…</p></div>`, "Masquer");
  const tour = async () => {
    n++;
    let m;
    try { m = await api("/api/mises_a_jour", { frais: true }); coupures = 0; }
    catch (e) {
      if (e.message === "auth") return;
      coupures++;
      vue(`<p class="attente" aria-busy="true">⏳ Serveur en cours de redémarrage (normal pendant l'installation)…</p><p class="mute">Nouvelle tentative automatique.</p>`);
      if (n < 400) setTimeout(tour, coupures > 3 ? 6000 : 3000);
      return;
    }
    const der = m.derniere || {}, pr = m.progression || {};
    if (der.id === id && der.resultat && der.resultat !== "en_cours") {
      const ok = der.resultat === "reussie" && (!m.installee || !m.installee.commit || m.installee.commit === commit);
      vue(ok ? `<p class="good">✔ ${retour ? "Retour effectué" : "Mise à jour installée"} et vérifiée par le serveur.</p><p class="reason">${esc(der.raison || "")}</p>`
        : `<p class="bad">✖ ${esc((MAJ_RES[der.resultat] || [0, der.resultat])[1])}</p><p class="reason">${esc(der.raison || "")}</p>`);
      render({ frais: true });
      return;
    }
    if (m.en_cours && der.id === id) {
      vue(`<div class="row"><span>${esc(pr.etape || "Démarrage")}</span><b>${esc(pr.n || 0)}/${esc(pr.sur || 4)}</b></div>
        <div class="bar"><i style="width:${Math.round(100 * (pr.n || 0) / (pr.sur || 4))}%"></i></div>
        <p class="reason">Ne fermez pas forcément l'application : la progression reste visible dans Réglages. Retour automatique en cas d'échec.</p>`);
    }
    if (n < 400) setTimeout(tour, 3000);
    else vue(`<p class="warn">Pas de résultat après 20 minutes : consultez Réglages › Mises à jour.</p>`);
  };
  setTimeout(tour, 2000);
}
function bindMaj(cmd) {
  for (const b of [$("#btn-maj"), $("#btn-maj-retour")].filter(Boolean)) b.onclick = () => run(async () => {
    const commit = b.dataset.commit, court = commit.slice(0, 12), retour = b.id === "btn-maj-retour";
    const d = (ui.maj && ui.maj.disponible) || {}, cles = await clesActives(), fid = cles.cles.length > 0 && await faceIdDisponible();
    const modifs = !retour && (d.modifications || []).length
      ? `<details open><summary>${d.modifications.length} modification(s)</summary><ul class="why">${d.modifications.slice(0, 20).map((x) => `<li>${esc(x.sujet)}</li>`).join("")}</ul></details>` : "";
    sheet(`<h2>${retour ? "Revenir à la version" : "Installer la version"} ${esc(court)} ?</h2>
      ${!retour && d.sujet ? `<p class="reason">${esc(d.sujet)} — ${esc((d.date || "").replace("T", " à ").slice(0, 19))}</p>` : ""}${modifs}
      <p>${retour ? "Le serveur revient à la version précédente déjà installée avec succès, redémarre les services puis contrôle leur fonctionnement. Les données ne sont pas rembobinées." : "Le serveur fait une sauvegarde vérifiée, installe la version, redémarre les services puis contrôle leur fonctionnement. En cas d'échec, l'ancienne version est restaurée automatiquement."}</p>
      <p class="reason">Interruption de quelques minutes. Capital, positions, historique et protections sont conservés. Le trading réel reste désactivé.</p>
      ${fid ? `<button class="btn primary" id="maj-faceid">Confirmer avec Face ID</button><button class="link" id="maj-secours"><span>Utiliser le mot de passe et la phrase (secours)</span></button>`
        : `${cles.disponible ? `<p class="mute">Face ID non configuré sur cet appareil : Réglages › Sécurité et Face ID.</p>` : ""}<button class="btn primary" id="maj-secours">Confirmer avec le mot de passe et la phrase</button>`}`, "Annuler");
    const secours = () => {
      sheet(`<h2>${retour ? "Revenir à" : "Installer"} ${esc(court)} — méthode de secours</h2>
        <input id="maj-pw" type="password" placeholder="Mot de passe" autocomplete="current-password"><input id="maj-code" inputmode="numeric" autocomplete="one-time-code" placeholder="Code à 6 chiffres (si double authentification)"><input id="maj-sp" type="password" name="phrase-signature" placeholder="Phrase de signature (jamais envoyée)" autocomplete="off" autocapitalize="off" spellcheck="false"><input id="maj-cf" placeholder="Tapez INSTALLER" autocapitalize="characters">
        <button class="btn primary" id="maj-go">Confirmer l'installation</button>`, "Annuler");
      $("#maj-go").onclick = () => run(async () => {
        if ($("#maj-cf").value.trim().toUpperCase() !== "INSTALLER") return sheet(`<p class="bad">Confirmation incorrecte : tapez INSTALLER.</p>`);
        const sig = await signed("update_request", { commit }, $("#maj-sp").value, $("#maj-pw").value);
        const r = await post("/api/control/mise_a_jour", { password: $("#maj-pw").value, code: $("#maj-code").value, confirmation: "INSTALLER", commit, ...sig });
        const res = demo ? r : await waitCommand(r.command_id);
        if (res.ok && sig.sig_nonce) suivreMaj(sig.sig_nonce, commit, retour);
        else sheet(`<p class="bad">✖ Refusé</p>${(res.reasons || []).map((x) => `<p class="reason">${esc(x)}</p>`).join("")}`);
      });
    };
    $("#maj-secours").onclick = secours;
    if ($("#maj-faceid")) $("#maj-faceid").onclick = () => run(async () => {
      sheet(`<p class="attente" aria-busy="true">Validation Face ID…</p>`);
      const { autorisation, assertion } = await avecFaceId({ action: retour ? "revenir" : "installer", commit });
      sheet(`<p class="attente" aria-busy="true">⏳ Autorisation transmise : vérification par le serveur…</p>`);
      const r = await post("/api/control/mise_a_jour_faceid", { commit, autorisation, assertion });
      const res = await waitCommand(r.command_id);
      if (res.ok) suivreMaj(autorisation.nonce, commit, retour);
      else {
        sheet(`<p class="bad">✖ Refusé</p>${(res.reasons || []).map((x) => `<p class="reason">${esc(x)}</p>`).join("")}<button class="btn" id="maj-secours2">Essayer la méthode de secours</button>`);
        $("#maj-secours2").onclick = secours;
      }
    });
  });
}

// PATCH 14.2 — Réglages › Sécurité et Face ID : clés d'accès (ajout, essai, révocation) et essai de la phrase
async function faceIdCard() {
  if (demo) return "";
  const r = await api("/api/passkeys", { frais: true }).catch(() => null);
  const fid = await faceIdDisponible();
  if (!r) return `<div class="card" id="faceid"><div class="card-t">${ICON.shield}<span class="grow">Sécurité et Face ID</span></div><p class="mute">État des clés d'accès indisponible.</p></div>`;
  const cles = r.cles || [];
  return `<div class="card" id="faceid"><div class="card-t">${ICON.shield}<span class="grow">Sécurité et Face ID</span></div>
    ${!r.disponible ? `<p class="warn">Clés d'accès indisponibles : domaine non configuré sur le serveur (NELYQOR_DOMAIN).</p>` : ""}
    ${!fid ? `<p class="mute">Face ID / clé d'accès non disponible dans ce navigateur. Sur iPhone : Safari ou l'application installée (iOS 16 ou plus).</p>` : ""}
    <p class="reason">Une clé d'accès permet d'autoriser les mises à jour par Face ID, sans ressaisir le mot de passe, le code et la phrase. Aucune donnée biométrique ne quitte l'iPhone. Le mode réel garde ses protections renforcées.</p>
    ${cles.length ? cles.map((c) => `<div class="row"><span>${esc(c.nom || "clé")}<br><span class="mute">ajoutée ${paris(c.cree_ms)}${c.utilisee_ms ? ` · utilisée ${paris(c.utilisee_ms)}` : ""}</span></span>
      ${c.revoquee_ms ? `<span class="pill inc">révoquée</span>` : `<button class="btn warn" data-pk-revoquer="${esc(c.id)}">Révoquer</button>`}</div>`).join("") : `<p class="mute">Aucune clé d'accès enregistrée.</p>`}
    ${r.disponible && fid ? `<button class="btn primary" id="pk-ajouter">${cles.some((c) => !c.revoquee_ms) ? "Ajouter cet appareil (nouvelle clé)…" : "Configurer Face ID…"}</button>` : ""}
    ${cles.some((c) => !c.revoquee_ms) && fid ? `<button class="btn" id="pk-essai">Vérifier le fonctionnement de Face ID</button>` : ""}
    <button class="btn" id="sig-essai">Vérifier ma phrase de signature…</button>
    <details><summary>Phrase oubliée ?</summary><p class="reason">Identifiant à chercher dans votre gestionnaire de mots de passe : <b>« Nelyqor Trading — Phrase secrète de confirmation »</b>.</p>
      <p class="reason">Le serveur ne connaît pas la phrase (il n'en garde qu'une empreinte) : elle ne peut être ni affichée ni retrouvée, seulement <b>remplacée depuis le serveur</b> par un administrateur : <code>sudo scripts/reinitialiser_phrase.sh</code> (procédure : docs/PHRASE_CONFIRMATION.md). Les clés Face ID devront ensuite être réinscrites.</p></details></div>`;
}
function bindFaceId(cmd) {
  const champsReauth = `<input id="pk-pw" type="password" placeholder="Mot de passe" autocomplete="current-password"><input id="pk-code" inputmode="numeric" autocomplete="one-time-code" placeholder="Code à 6 chiffres (si double authentification)">`;
  const champPhrase = `<input id="pk-sp" type="password" name="phrase-signature" placeholder="Phrase de signature (jamais envoyée)" autocomplete="off" autocapitalize="off" spellcheck="false">`;
  if ($("#pk-ajouter")) $("#pk-ajouter").onclick = () => {
    sheet(`<h2>Configurer Face ID</h2><p>Une authentification forte est exigée : mot de passe, code à 6 chiffres et phrase de signature (la phrase n'est jamais envoyée ; elle signe la nouvelle clé pour le moteur et l'agent de mise à jour).</p>
      <input id="pk-nom" maxlength="40" placeholder="Nom de l'appareil" value="iPhone">${champsReauth}${champPhrase}
      <button class="btn primary" id="pk-go">Continuer avec Face ID</button>`, "Annuler");
    $("#pk-go").onclick = () => run(async () => {
      const pw = $("#pk-pw").value, code = $("#pk-code").value, phrase = $("#pk-sp").value, nom = ($("#pk-nom").value || "iPhone").trim().slice(0, 40);
      if (!phrase) throw new Error("phrase de signature requise");
      const o = await post("/api/passkeys/options_inscription", { password: pw, code });
      const { cle, credential } = await creer(o.options);
      const fields = { credential_id: cle.credentialId, cle_publique_sha256: await sha256hex(cle.raw), nom, rp_id: o.options.rp.id };
      const sig = await signed("passkey_enroll", fields, phrase, pw);
      await cmd("/api/passkeys/inscrire", { jeton: o.jeton, credential, nom, cle_publique: cle.cle, ...sig });
    });
  };
  if ($("#pk-essai")) $("#pk-essai").onclick = () => run(async () => {
    const { autorisation, assertion } = await avecFaceId({ action: "verification" });
    await cmd("/api/passkeys/essai", { autorisation, assertion });
  });
  document.querySelectorAll("[data-pk-revoquer]").forEach((b) => { b.onclick = () => {
    const cible = b.dataset.pkRevoquer;
    sheet(`<h2>Révoquer cette clé d'accès ?</h2><p>Elle ne pourra plus autoriser aucune action (moteur et agent de mise à jour). Appareil perdu : utilisez la méthode par mot de passe et phrase.</p>
      <button class="btn warn" id="pk-rv-fid">Révoquer avec Face ID (autre appareil ou celui-ci)</button>
      <details><summary>Avec le mot de passe et la phrase</summary>${champsReauth}${champPhrase}<button class="btn warn" id="pk-rv-sp">Révoquer</button></details>`, "Annuler");
    $("#pk-rv-fid").onclick = () => run(async () => {
      const { autorisation, assertion } = await avecFaceId({ action: "revoquer_cle", cible });
      await cmd("/api/passkeys/revoquer", { cible, autorisation, assertion });
    });
    $("#pk-rv-sp").onclick = () => run(async () => {
      const pw = $("#pk-pw").value, sig = await signed("passkey_revoke", { cible }, $("#pk-sp").value, pw);
      await cmd("/api/passkeys/revoquer", { cible, password: pw, code: $("#pk-code").value, ...sig });
    });
  }; });
  if ($("#sig-essai")) $("#sig-essai").onclick = () => {
    sheet(`<h2>Vérifier ma phrase de signature</h2><p>Contrôle sans effet : le mot de passe et le code sont vérifiés par l'API, la phrase par le moteur (elle n'est jamais envoyée).</p>${champsReauth}${champPhrase}
      <button class="btn primary" id="sig-go">Vérifier</button>`, "Annuler");
    $("#sig-go").onclick = () => run(async () => {
      const pw = $("#pk-pw").value, sig = await signed("signature_test", { test: "phrase" }, $("#pk-sp").value, pw);
      await cmd("/api/control/essai_signature", { password: pw, code: $("#pk-code").value, ...sig });
    });
  };
}

// PATCH 7 — courbe du capital : ligne fine, dégradé discret, référence au capital initial (+ apports), repères des
// achats (▲) et ventes (▼), lecture tactile du montant, de la date et de l'heure. Données réelles uniquement.
let courbeCur = null;
function periodeCur() { try { return localStorage.getItem("periode") || "7j"; } catch (_) { return "7j"; } }
const dateHeure = (t) => new Date(t).toLocaleString("fr-FR", { day: "2-digit", month: "2-digit", year: "2-digit", hour: "2-digit", minute: "2-digit" });
function courbe(c, repli) {
  const per = periodeCur();
  const tabs = `<div class="periodes" role="tablist" aria-label="Période">${PERIODES.map(([k, l]) => `<button type="button" role="tab" class="${k === per ? "on" : ""}" data-periode="${k}" aria-selected="${k === per}">${l}</button>`).join("")}</div>`;
  if (!c) return tabs + chart(repli);
  const W = 300, Hh = 120, g = courbeGeom(c.points, c.marqueurs, W, Hh);
  courbeCur = g;
  if (!g) return `${tabs}<p class="mute">Pas encore assez d'historique sur cette période.</p>`;
  const col = g.up ? "#34d399" : "#fb7185";
  const id = `g${++gradSeq}`;
  const line = g.pts.map((p, i) => `${i ? "L" : "M"}${p[0]},${p[1]}`).join("");
  const ref = g.refPts.map((p, i) => `${i ? "L" : "M"}${p[0]},${p[1]}`).join("");
  const mk = g.marks.map((m) => m.cote === "achat"
    ? `<path class="mk buy" d="M${m.x},${m.y + 3}l-3.5,6h7z"><title>Achat ${esc(m.marche)} ${esc(m.montant_eur)} €</title></path>`
    : `<path class="mk sell" d="M${m.x},${m.y - 3}l-3.5,-6h7z"><title>Vente ${esc(m.marche)} ${esc(m.montant_eur)} €</title></path>`).join("");
  const d = g.data[g.data.length - 1];
  return `${tabs}<div class="courbe-wrap"><div class="courbe-tip" id="courbe-tip" aria-live="polite"><b>${eur(d.v)}</b><span>${esc(dateHeure(d.t))}</span></div>
    <svg class="chart courbe" id="courbe" viewBox="0 0 ${W} ${Hh}" preserveAspectRatio="none" role="img" aria-label="évolution du capital sur la période">
    <defs><linearGradient id="${id}" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="${col}" stop-opacity=".22"/><stop offset="1" stop-color="${col}" stop-opacity="0"/></linearGradient></defs>
    <path d="${line}L${W},${Hh}L0,${Hh}Z" fill="url(#${id})"/>
    <path class="ref" d="${ref}" fill="none" stroke-dasharray="3 3" vector-effect="non-scaling-stroke"/>
    <path d="${line}" fill="none" stroke="${col}" stroke-width="1.6" stroke-linejoin="round" stroke-linecap="round" vector-effect="non-scaling-stroke"/>
    ${mk}<line id="courbe-x" class="curseur" x1="0" x2="0" y1="0" y2="${Hh}" vector-effect="non-scaling-stroke" visibility="hidden"/></svg></div>
    <div class="chart-axis"><span>min ${eur(g.min)}</span><span class="ref-l">- - capital de départ ${eur(c.points[c.points.length - 1].ref)}</span><span>max ${eur(g.max)}</span></div>
    ${g.marks.length ? `<div class="chart-axis"><span><span class="mk-l buy">▲</span> achats ${g.marks.filter((m) => m.cote === "achat").length} · <span class="mk-l sell">▼</span> ventes ${g.marks.filter((m) => m.cote === "vente").length}</span></div>` : ""}`;
}
function bindCourbe() {
  document.querySelectorAll("[data-periode]").forEach((b) => { b.onclick = () => {
    try { localStorage.setItem("periode", b.dataset.periode); } catch (_) { /* navigation privée */ }
    render();
  }; });
  const svg = $("#courbe"), tip = $("#courbe-tip"), cur = $("#courbe-x");
  if (!svg || !courbeCur) return;
  const g = courbeCur;
  const show = (ev) => {
    const r = svg.getBoundingClientRect();
    const x = ((ev.clientX - r.left) / r.width) * 300;
    let k = 0;
    for (let i = 1; i < g.pts.length; i++) if (Math.abs(g.pts[i][0] - x) < Math.abs(g.pts[k][0] - x)) k = i;
    const d = g.data[k];
    const m = g.marks.find((mm) => Math.abs(mm.x - g.pts[k][0]) < 3);
    tip.innerHTML = `<b>${eur(d.v)}</b><span>${esc(dateHeure(d.t))}</span>${m ? `<span class="${m.cote === "achat" ? "buy" : "sell"}">${m.cote === "achat" ? "Achat" : "Vente"} ${esc(m.marche)} · ${eur(m.montant_eur)}</span>` : ""}`;
    cur.setAttribute("x1", g.pts[k][0]); cur.setAttribute("x2", g.pts[k][0]); cur.setAttribute("visibility", "visible");
  };
  svg.style.touchAction = "pan-y";
  svg.onpointerdown = svg.onpointermove = show;
  svg.onpointerleave = svg.onpointercancel = () => cur.setAttribute("visibility", "hidden");
}
function spark(values, upHint) {
  const lp = linePoints(values, 76, 30, 3);
  if (!lp) return `<svg class="spark" viewBox="0 0 76 30" aria-hidden="true"></svg>`;
  const up = upHint ?? lp.up;
  return `<svg class="spark" viewBox="0 0 76 30" aria-hidden="true"><polyline fill="none" stroke="${up ? "#34d399" : "#fb7185"}" stroke-width="1.8" stroke-linejoin="round" points="${lp.pts.map((p) => p.join(",")).join(" ")}"/></svg>`;
}

// total puis composantes ; un écart entre les deux calculs est AFFICHÉ avec sa cause, jamais un total faux en silence
function pnlRows(pf, p) {
  const c = pnlCoherence(pf);
  return `<div class="row"><span>Résultat total ${q("pnl")}</span><b class="${cls(pf.pnl_trading_eur)}" id="${p}pnl-total">${eur(pf.pnl_trading_eur)}</b></div>
    <div class="row sub"><span>dont réalisé ${q("realise")}</span><b class="${cls(pf.pnl_realise_eur)}" id="${p}pnl-realise">${eur(pf.pnl_realise_eur)}</b></div>
    <div class="row sub"><span>dont latent ${q("latent")}</span><b class="${cls(pf.pnl_latent_eur)}" id="${p}pnl-latent">${eur(pf.pnl_latent_eur)}</b></div>
    ${pf.valorisation_perimee ? `<p class="reason warn" id="${p}valo-maj">⏳ Valorisation en cours de mise à jour : une exécution est plus récente que la dernière valorisation du robot. Les montants ne sont pas affichés tant qu'ils ne sont pas à jour.</p>` : ""}
    ${pf.valorisation_recalculee ? `<p class="reason" id="${p}valo-recalc">Valorisation recalculée depuis les dernières exécutions et les derniers cours (${esc(pf.valorisation_ts || "")}).</p>` : ""}
    ${c.ok ? "" : `<div class="alert orange" id="${p}pnl-ecart"><div class="alert-t">Attention — écart de ${eur(c.ecart)} entre le total et réalisé + latent</div><div class="alert-x">${esc(c.raison)}</div></div>`}`;
}

// PATCH 23 : deux rendements nommés sans ambiguïté, calculés sur la même valorisation que le résultat
function rendementRows(pf, p) {
  return `<div class="row"><span>Rendement simple depuis le départ</span><b class="${cls(pf.rendement_simple)}" id="${p}rdt-simple">${spct(pf.rendement_simple)}</b></div>
    <div class="row sub"><span>Rendement pondéré dans le temps ${q("twr")}</span><b class="${cls(pf.twr)}" id="${p}twr">${spct(pf.twr)}</b></div>
    ${pf.valorisation_source ? `<p class="mute">Valorisation : ${esc(pf.valorisation_source)}. Résultat = capital actuel − capital engagé ; rendement simple = résultat ÷ capital engagé ; le rendement pondéré neutralise les apports.</p>` : ""}`;
}

function alertsCard(st, pf, inc) {
  const al = alertsFrom(st, pf);
  const day = Date.now() - 86_400_000;
  const notes = ((inc && inc.notifications) || []).filter((n) => Number(n.ts) >= day).slice(0, 3);
  return `<div class="card" id="alerts"><div class="card-t">${ICON.bell}<span class="grow">Alertes importantes</span>${q("alertes")}</div>
    ${al.length ? al.map((a) => `<div class="alert ${a.niveau}${a.cle === "non_protegee" ? " unprot" : ""}" data-alert="${esc(a.cle)}"${a.marche ? ` data-market="${esc(a.marche)}"` : ""}>
      <div class="alert-t">${a.niveau === "rouge" ? "⚠ ALERTE" : "Attention"} — ${esc(a.titre)}</div><div class="alert-x">${esc(a.texte)}</div></div>`).join("")
    : `<p class="ok-line" id="no-alert">${ICON.check}<span>✔ Aucune alerte importante.</span></p>`}
    ${notes.length ? `<p class="mute">Messages récents du robot (24 h)</p>${notes.map((n) => `<p class="reason">${paris(n.ts)} · ${esc(n.message)}</p>`).join("")}` : ""}
  </div>`;
}

// PATCH 13 — états précis : protection active / déclenchée (vente en cours) / vente impossible sous le minimum
// (position résiduelle non protégée) / reste négligeable ; une vente exécutée apparaît dans l'historique (« Vente complète »)
const ETATS_PROT = { DECLENCHEE: "⏳ Protection déclenchée — vente en cours", VENTE_IMPOSSIBLE_MINIMUM: "⚠ Vente impossible sous le minimum — position résiduelle NON protégée",
  RESIDU_NEGLIGEABLE: "Reste négligeable (≤ 0,01 €) — invendable, sans risque significatif" };
function protLine(r) {
  if (r.statut === "actif") return `<span class="prot-ok">✔ Protection active · Stop actif chez l'échange${r.declencheur ? " · déclenchement " + prixFmt(r.declencheur) : ""}</span>`;
  if (ETATS_PROT[r.etat]) return `<span class="${r.statut === "residu" ? "mute" : "prot-ko"}">${ETATS_PROT[r.etat]}</span>`;
  return `<span class="prot-ko">⚠ NON PROTÉGÉE${r.statut === "inconnue" ? " (protection non confirmée)" : ""}</span>`;
}

// PATCH 9 — cartes de positions (maquette validée) : logo, cours, prix moyen d'achat, rendement latent, stratégie,
// protection, flèche vers la fiche. Un stop théorique n'est jamais présenté comme actif.
const pxOf = (mk, m) => { const r = ((mk && mk.rows) || []).find((x) => x.market === m); return r && r.price ? Number(r.price) : null; };
function positionsCard(pf, mk) {
  const rows = positionRows(pf);
  return `<div class="card" id="positions"><div class="card-t">${ICON.wallet}<span class="grow">Positions ouvertes (${rows.length})</span>${q("positions")}</div>
    ${rows.length ? rows.map((r) => {
      const cur = pxOf(mk, r.marche), avg = Number(r.cout_moyen_eur), lat = cur && avg > 0 ? cur / avg - 1 : null;
      const ok = r.statut === "actif" || r.statut === "residu";
      return `<button type="button" class="pos ${ok ? "ok" : "ko"}" data-market="${esc(r.marche)}" data-statut="${r.statut}" data-pos="${esc(r.marche)}">
      <div class="pos-head">${coin(r.marche)}<div class="pos-id"><b>${esc(r.marche)}</b>${r.mode === "real" ? ` <span class="pill real">RÉEL</span>` : ""}
        <span class="mute">${ICON.markets} ${esc(r.strategie ? nomStrategie(r.strategie) : "stratégie inconnue")}</span></div>
        <span class="pill ${ok ? "ok" : "inc"}">${r.statut === "residu" ? "Reste négligeable" : ok ? `${ICON.shield} Protégée` : r.etat === "DECLENCHEE" ? `${ICON.alert} Vente en cours` : `${ICON.alert} Non protégée`}</span>${ICON.chevron}</div>
      <div class="pos-px"><b>${cur ? prixFmt(cur) : "cours indisponible"}</b>${lat !== null ? `<b class="${cls(lat)}">${spct(lat)}</b>` : ""}</div>
      <div class="row mute"><span>Qté : ${r.quantite ? Number(r.quantite).toLocaleString("fr-FR", { maximumFractionDigits: 8 }) : "—"}</span><span>Entrée : ${prixFmt(r.cout_moyen_eur)}</span></div>
      <div class="prot">${protLine(r)}</div>
      ${!ok ? `<p class="reason bad">⚠ NON PROTÉGÉE : ${esc(r.raison || "raison non publiée par le robot")}${r.stop_vise && Number(r.stop_vise) ? ` — stop visé ${prixFmt(r.stop_vise)} : calcul, PAS un ordre actif` : ""}</p>` : ""}</button>`;
    }).join("") : `<p class="mute">Aucune position ouverte.</p>`}
  </div>`;
}
function clotureesCard(c) {
  const l = (c && c.positions) || [];
  if (!l.length) return "";
  return `<div class="card" id="cloturees"><div class="card-t">${ICON.swap}<span class="grow">Positions clôturées</span></div>
    ${l.slice(0, 8).map((x) => `<button type="button" class="tx" data-pos="${esc(x.marche)}">${coin(x.marche, true)}<div class="id"><b>${esc(x.marche)}</b><span>${paris(x.ouverture_ms)} → ${paris(x.cloture_ms)}</span></div>
      <div class="amt"><b class="${cls(x.resultat_eur)}">${eur(x.resultat_eur)}</b><div class="mute">${x.rendement !== null ? spct(x.rendement) : ""} · frais ${eur(x.frais_eur)}</div></div></button>`).join("")}</div>`;
}

function txRow(x) {
  const total = Number(x.amount) * Number(x.price);
  const real = x.mode === "real";
  const lib = x.side === "buy" ? (x.nature === "renfort" ? "Achat (renfort)" : "Achat") : x.side === "sell"
    ? (x.nature === "vente_complete" ? "Vente complète" : x.nature === "vente_partielle" ? "Vente partielle" : "Vente") : esc(x.side);
  return `<div class="tx" data-fill="${esc(x.id)}">${coin(x.market, true)}<div class="id"><b>${lib} ${esc(baseOf(x.market))}${real ? ` <span class="pill real">RÉEL</span>` : ""}</b>
    <span>${paris(x.ts)} · ${Number(x.amount).toLocaleString("fr-FR", { maximumFractionDigits: 8 })} × ${prixFmt(x.price)}${real ? "" : " · simulé"}</span></div>
    <div class="amt"><b>${eur(total)}</b><div class="mute">frais ${eur(x.fee_eur)}</div></div></div>`;
}

function riskCard(mk, pf) {
  const r = riskSummary(mk);
  const expo = pf.positions_eur && Number(pf.equity_eur) > 0 ? Number(pf.positions_eur) / Number(pf.equity_eur) : null;
  return `<div class="card" id="risque"><div class="card-t">${ICON.shield}<span class="grow">Niveau de risque</span>${q("risque")}</div>
    ${r.note === null ? `<p class="mute">${esc(r.texte)}</p>` : `<div class="row"><span>Note la plus haute actuellement</span><b class="${r.reduit ? "warn" : "good"}">${Math.round(r.note)}/100</b></div>
      <div class="gauge" role="img" aria-label="note ${Math.round(r.note)} sur 100, seuil ${RISK_CUT}"><div class="fill ${r.reduit ? "hi" : ""}" style="width:${Math.max(0, Math.min(100, r.note))}%"></div><div class="mark" style="left:${RISK_CUT}%"></div></div>
      <p class="reason">${esc(r.marche)} · ${esc(r.strategie)} — ${esc(r.texte)}</p>`}
    <p class="reason">Règle des ${RISK_CUT}/100 : au-delà, la somme engagée est réduite automatiquement (jamais augmentée).</p>
    ${expo !== null ? `<div class="row"><span>Part du capital investie</span><b>${pct(expo)}</b></div>` : ""}
  </div>`;
}

function robotCard(st) {
  const dot = (ok, oui, non) => `<b class="${ok ? "good" : "bad"}">${ok ? "● " + oui : "● " + non}</b>`;
  const age = st.heartbeat_age_s == null ? "—" : st.heartbeat_age_s < 120 ? `il y a ${Math.round(st.heartbeat_age_s)} s` : `il y a ${Math.round(st.heartbeat_age_s / 60)} min`;
  return `<div class="card" id="robot"><div class="card-t">${ICON.robot}<span class="grow">État du robot</span>${q("robot")}</div>
    <div class="row"><span>Robot</span>${dot(st.moteur_vivant !== false && st.heartbeat_age_s != null, "vivant", "silencieux")}</div>
    <div class="row"><span>Données de marché</span>${dot(!st.moteur_perime, "fraîches" + (st.donnees_age_s != null ? ` (${Math.round(st.donnees_age_s)} s)` : ""), "périmées")}</div>
    ${st.moteur_perime && causeDonnees(st) ? `<p class="reason">${esc(causeDonnees(st))}</p>` : ""}
    <div class="row"><span>Flux temps réel (WebSocket)</span>${st.flux_temps_reel ? dot(st.flux_temps_reel.connecte && st.flux_temps_reel.vivant, `connecté · ${st.flux_temps_reel.marches ?? 0} marchés`, st.flux_temps_reel.connecte ? "connecté, silencieux" : "déconnecté") : `<span class="mute">non utilisé</span>`}</div>
    ${st.derniere_erreur ? `<div class="row"><span>Dernière erreur</span><b class="warn">${esc(st.derniere_erreur.type)} · ${esc(st.derniere_erreur.date)}</b></div>` : ""}
    <div class="row"><span>Guardian</span>${statePill(st.etat)}</div>
    <div class="row"><span>Motif</span><span>${esc(st.raison || "—")}</span></div>
    <div class="row"><span>Dernier signe de vie</span><span>${esc(st.dernier_heartbeat)} (${age})</span></div>
    <div class="row"><span>Ordres à statut inconnu</span><b class="${st.ordres_inconnus ? "bad" : ""}">${st.ordres_inconnus}</b></div>
    <div class="row"><span>Flux non identifiés</span><b class="${st.flux_non_identifies ? "warn" : ""}">${st.flux_non_identifies}</b></div>
  </div>`;
}

function labCard(suivi) {
  const gens = [
    ["v1", "Génération v1", "Figée le 25/11/2026 · suivie chaque jour", ["Non déployée", "sim"], ICON.cube],
    ["v2", "Génération v2", "Figée (phase 4) · suivie chaque jour", ["Non déployée", "sim"], ICON.cube],
    ["v3", "Génération v3", "Figée (phase 5) · suivie chaque jour", ["Non déployée", "sim"], ICON.cube],
    ["e1", "Génération E1", "Expérimentale · simulation uniquement", ["Simulation", "pause"], ICON.flask],
  ];
  const g = (suivi && suivi.generations) || {};
  const line = (k) => {
    const d = g[k];
    if (!d) return `<span class="mute">Suivi détaillé non disponible sur ce serveur (voir le résumé GitHub Actions « nelyqor-prospective »).</span>`;
    const ch = d.journal && d.journal.chaine ? (d.journal.chaine.intacte ? "chaîne intacte" : d.journal.chaine.intacte === false ? "CHAÎNE ROMPUE" : "journal vide") : "";
    return `<span class="mute">${esc(d.donnees || `${d.journal.lignes} ligne(s) de journal`)}${ch ? " · " + esc(ch) : ""} · critères : ${esc(d.criteres_figes["6_mois"])}</span>`;
  };
  return `<div class="card" id="labo"><div class="card-t">${ICON.flask}<span class="grow">Stratégies &amp; modèles — laboratoire</span>${q("labo")}</div>
    ${gens.map(([k, t, s, [p, pc], ic]) => `<div class="gen">${icoBox(ic)}<div class="grow"><div class="gen-t"><b>${t}</b><span class="pill ${pc}">${esc(p)}</span></div><span class="mute">${esc(s)}</span>${line(k)}</div></div>`).join("")}
    <div class="gen danger">${icoBox(ICON.markets)}<div class="grow"><div class="gen-t"><b>Short (pari à la baisse) ${q("short")}</b><span class="pill inc">expérimental, non déployable</span></div><span class="mute">Bitvavo ne le permet pas par son API : simulation seulement.</span></div></div>
    <p class="reason">Aucune de ces stratégies n'est validée : verdict possible seulement après 6 puis 12 mois de suivi.</p>
  </div>`;
}

// ---------------------------------------------------------------- PATCH 14 (accueil) : portefeuilles
// PATCH 15 : portefeuille principal seul ; les portefeuilles adaptatifs arrêtés sont consultables dans leurs archives.
// Courbes : points réels seulement (interpolation monotone, sans dépassement), dégradé, couleur par portefeuille,
// lecture tactile (valeur + date). Les géométries sont gardées en mémoire pour la lecture tactile, sans recalcul.
const GEO = new Map();
// PATCH 17 : identifiant STABLE (empreinte du contenu) au lieu d'un compteur : avant, chaque rendu produisait un HTML
// différent (pf1, pf2…), la page était donc reconstruite en entier toutes les 30 s, et GEO grossissait sans fin.
const empreinte = (txt) => { let h = 2166136261; for (let i = 0; i < txt.length; i++) { h ^= txt.charCodeAt(i); h = Math.imul(h, 16777619); } return (h >>> 0).toString(36); };
const LIES = new WeakSet();   // nœuds déjà équipés d'écouteurs (un nœud conservé n'en reçoit jamais deux fois)
function purgerGeo() { for (const id of GEO.keys()) if (!document.getElementById(id)) GEO.delete(id); }
function periodePf() { try { const p = localStorage.getItem("periodePf"); return PERIODES_PF.some(([k]) => k === p) ? p : "24h"; } catch (_) { return "24h"; } }
// PATCH 15 : graduations à la précision de leur PAS (jamais deux graduations identiques à cause d'un arrondi)
const eur0 = (v, pas) => { const d = pas ? Math.min(6, Math.max(0, -Math.floor(Math.log10(pas) + 1e-9))) : (Math.abs(v) >= 100 ? 0 : 2);
  return Number(v).toLocaleString("fr-FR", { style: "currency", currency: "EUR", minimumFractionDigits: d, maximumFractionDigits: d }); };
const heureAxe = (t, span) => new Date(t).toLocaleString("fr-FR", span > 2 * 86_400_000 ? { day: "2-digit", month: "2-digit" } : { hour: "2-digit", minute: "2-digit" });
const periodesPf = () => { const per = periodePf(); return `<div class="pf-periodes" role="tablist" aria-label="Période">${PERIODES_PF.map(([k, l]) => `<button type="button" role="tab" class="${k === per ? "on" : ""}" data-periode-pf="${k}" aria-selected="${k === per}">${l}</button>`).join("")}</div>`; };
function graphePf(points, couleur, { grand = false, cible = "", label = "évolution" } = {}) {
  const W = 300, H = grand ? 150 : 110, g = pfGeom(points, W, H);
  if (!g) return `<p class="mute pf-vide">Pas encore assez de valeurs enregistrées sur cette période.</p>`;
  const line = cheminMonotone(g.pts), last = g.pts[g.pts.length - 1];
  const id = `pf${empreinte(`${line}|${couleur}|${grand}|${cible}|${g.ticks.map((t) => t.v).join(",")}|${g.xt.join(",")}`)}`;
  GEO.set(id, g);
  return `<div class="pf-graphe${cible ? " cliquable" : ""}"${cible ? ` data-goto="portefeuilles" data-cible="${esc(cible)}"` : ""}>
    <div class="pf-tip" id="${id}-tip" aria-live="polite"></div>
    <div class="pf-plot"><svg class="pf-svg" id="${id}" data-geo="${id}" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" role="img" aria-label="${esc(label)}">
      <defs><linearGradient id="${id}-g" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="${couleur}" stop-opacity=".32"/><stop offset="1" stop-color="${couleur}" stop-opacity="0"/></linearGradient></defs>
      ${g.ticks.map((t) => `<line class="pf-grille" x1="0" x2="${W}" y1="${t.y}" y2="${t.y}" vector-effect="non-scaling-stroke"/>`).join("")}
      <path d="${line}L${W},${H}L0,${H}Z" fill="url(#${id}-g)"/>
      <path d="${line}" fill="none" stroke="${couleur}" stroke-width="${grand ? 2.4 : 2}" stroke-linejoin="round" stroke-linecap="round" vector-effect="non-scaling-stroke"/>
      <line id="${id}-x" class="curseur" x1="0" x2="0" y1="0" y2="${H}" vector-effect="non-scaling-stroke" visibility="hidden"/></svg>
      <span class="pf-point" id="${id}-p" style="left:calc((100% - 58px) * ${last[0] / W});top:${(last[1] / H) * 100}%;background:${couleur}"></span>
      <div class="pf-y">${g.ticks.map((t) => `<span style="top:${(t.y / H) * 100}%">${esc(eur0(t.v, g.pas))}</span>`).join("")}</div></div>
    <div class="pf-x">${g.xt.map((t) => `<span>${esc(heureAxe(t, g.t1 - g.t0))}</span>`).join("")}</div></div>`;
}
function bindGraphes() {
  document.querySelectorAll("[data-geo]").forEach((svg) => {
    const id = svg.dataset.geo, g = GEO.get(id), tip = $(`#${id}-tip`), cur = $(`#${id}-x`), pt = $(`#${id}-p`);
    if (!g) return;
    const show = (ev) => {
      const r = svg.getBoundingClientRect(), x = ((ev.clientX - r.left) / r.width) * 300;
      let k = 0;
      for (let i = 1; i < g.pts.length; i++) if (Math.abs(g.pts[i][0] - x) < Math.abs(g.pts[k][0] - x)) k = i;
      const d = g.data[k], [px, py] = g.pts[k], H = svg.viewBox.baseVal.height;
      tip.innerHTML = `<b>${eur(d.v)}</b><span>${esc(dateHeure(d.t))}</span>`; tip.classList.add("on");
      cur.setAttribute("x1", px); cur.setAttribute("x2", px); cur.setAttribute("visibility", "visible");
      pt.style.left = `calc((100% - 58px) * ${px / 300})`; pt.style.top = `${(py / H) * 100}%`;
    };
    const fin = () => { cur.setAttribute("visibility", "hidden"); tip.classList.remove("on"); const l = g.pts[g.pts.length - 1]; pt.style.left = `calc((100% - 58px) * ${l[0] / 300})`; pt.style.top = `${(l[1] / svg.viewBox.baseVal.height) * 100}%`; };
    // glisser = lecture des valeurs ; simple pression = ouverture du détail (graphique de l'accueil)
    let x0 = null, glisse = false;
    svg.style.touchAction = "pan-y";
    svg.onpointerdown = (ev) => { x0 = ev.clientX; glisse = false; show(ev); };
    svg.onpointermove = (ev) => { if (x0 !== null && Math.abs(ev.clientX - x0) > 6) glisse = true; if (x0 !== null || ev.pointerType === "mouse") show(ev); };
    svg.onpointerup = () => { x0 = null; };
    svg.onpointerleave = svg.onpointercancel = () => { x0 = null; fin(); };
    if (!LIES.has(svg)) { LIES.add(svg); svg.addEventListener("click", (ev) => { if (glisse) { ev.stopPropagation(); glisse = false; } }, true); }
  });
  document.querySelectorAll("[data-periode-pf]").forEach((b) => { b.onclick = () => {
    try { localStorage.setItem("periodePf", b.dataset.periodePf); } catch (_) { /* navigation privée */ }
    render();
  }; });
  document.querySelectorAll("[data-cible]").forEach((b) => { if (LIES.has(b)) return; LIES.add(b); b.addEventListener("click", () => { ui.pfCible = b.dataset.cible; }, true); });
}
const varTxt = (r, p) => (r === null || r === undefined ? "—" : `${Number(r) > 0 ? "+" : ""}${eur(r)}${p !== null && p !== undefined ? ` (${spct(p)})` : ""}`);
const couleurPf = (k) => COULEURS_PF[k] || COULEURS_PF.principal;
const jourFr = (t) => (t ? new Date(t).toLocaleDateString("fr-FR", { timeZone: "Europe/Paris", day: "2-digit", month: "long", year: "numeric" }) : "non enregistrée");
// Version 2026.12 : UN SEUL portefeuille principal sur l'accueil (capital total, disponible, investi, résultats,
// graphique de performance). Les portefeuilles expérimentaux ne sont JAMAIS additionnés : onglet IA uniquement.
function portefeuillePrincipal(pp, pf, reel) {
  // PATCH 23 : capital, variation et résultat issus de la MÊME réponse que « Résultat total » (avant : deux requêtes
  // évaluées à des instants différents, −29,11 € et −29,41 € affichés ensemble)
  const val = pf.equity_eur ?? pp.valeur_eur;
  const res = pf.pnl_trading_eur !== undefined ? pf.pnl_trading_eur : pp.resultat_eur;
  const rdt = pf.rendement_simple !== undefined ? pf.rendement_simple : pp.rendement;
  return `<div class="card hero pf-hero ${reel ? "real" : "sim"}" id="capital-card">
    <div class="pf-tete"><span class="mute">Mon portefeuille</span><span class="pill ${reel ? "real" : "ok"}">${reel ? "RÉEL" : "Simulation"}</span></div>
    <div class="cap-label">${reel ? "Capital RÉEL total" : "Capital FICTIF total"} ${q(reel ? "mode" : "capital")}</div>
    <div class="big" id="pf-total">${eur(val)}</div>
    <div class="pf-var ${cls(res)}" id="pf-var">${varTxt(res, rdt)} <span class="mute">depuis le départ</span></div>
    <div class="mute" id="pf-engage">${pf.capital_engage_eur !== undefined && Number(pf.apports_nets_eur) !== 0 ? `Capital engagé : ${eur(pf.capital_engage_eur)} (départ ${eur(pf.capital_initial_eur)} + apports ${eur(pf.apports_nets_eur)})` : `Capital initial : ${eur(pf.capital_engage_eur ?? pp.capital_initial_eur)}`}</div>
    ${reel ? `<p class="reason bad">Argent réel : il peut être perdu en totalité.</p>` : `<p class="reason">Ces euros n'existent pas : c'est un entraînement, aucun ordre réel n'est envoyé.</p>`}
    ${graphePf(pp.points, COULEURS_PF.total, { grand: true, cible: "principal", label: "performance du portefeuille principal" })}
    ${periodesPf()}
    <div class="row"><span>Capital disponible</span><b id="pf-dispo">${eur(pp.disponible_eur)}</b></div>
    <div class="row"><span>Investissements en cours</span><b id="pf-investi">${eur(pp.investi_eur)}</b></div>
    ${pnlRows(pf, "")}
    <div class="row"><span>Frais cumulés ${q("frais")}</span><span id="frais">${eur(pf.frais_eur)}</span></div>
    ${rendementRows(pf, "")}
    ${pf.pnl_note ? `<p class="reason">${esc(pf.pnl_note)}${pf.valorisation_ts ? ` (valorisation : ${esc(pf.valorisation_ts)})` : ""}</p>` : ""}
    <button class="link" data-goto="capital" id="go-capital"><span>Détail financier, protections et historique</span>${ICON.chevron}</button>
  </div>`;
}
function detailPf(p) {
  const adapt = p.cle !== "principal";
  return `<section class="card pf-detail" id="pf-${esc(p.cle)}">
    <div class="pf-carte-t"><span class="pf-ico" style="color:${couleurPf(p.cle)}">${ICON.wallet}</span><div class="grow"><b>${esc(p.nom)}</b><span class="mute">${esc(p.sous_titre)}</span></div><span class="pill ${adapt ? "sim" : "ok"}">${adapt ? "virtuel" : esc(ui.pfMode === "real" ? "RÉEL" : "fictif")}</span></div>
    <div class="pf-val big">${eur(p.valeur_eur)}</div><div class="${cls(p.resultat_eur)}">${varTxt(p.resultat_eur, p.rendement)}</div>
    ${graphePf(p.points, couleurPf(p.cle), { label: `évolution du portefeuille ${p.nom}` })}
    <div class="row"><span>Capital de départ</span><b>${eur(p.capital_initial_eur)}</b></div>
    <div class="row"><span>Capital disponible</span><b>${eur(p.disponible_eur)}</b></div>
    <div class="row"><span>Montant investi</span><b>${eur(p.investi_eur)}</b></div>
    <div class="row"><span>Gains et pertes</span><b class="${cls(p.resultat_eur)}">${varTxt(p.resultat_eur, p.rendement)}</b></div>
    <div class="row"><span>Frais cumulés</span><span>${eur(p.frais_eur)}</span></div>
    <div class="row"><span>Démarrage</span><span>${esc(jourFr(p.debut_ms))}</span></div>
    ${p.debut_note ? `<p class="mute">Date de démarrage : ${esc(p.debut_note)}.${adapt && p.suivi_depuis_ms ? ` Valeurs relevées chaque minute depuis le ${esc(dateHeure(p.suivi_depuis_ms))} : aucun historique antérieur n'est reconstitué.` : ""}</p>` : ""}
    ${p.valorisation_perimee ? `<p class="reason warn">⏳ Valorisation en cours de mise à jour.</p>` : ""}
    <h3>Stratégie</h3><p class="reason">${esc(p.strategie)}</p>
    <h3>Mes investissements</h3>
    <div class="inv" data-inv="${esc(p.cle)}"><p class="mute">Chargement…</p></div>
  </section>`;
}

// Version 2026.12 — onglet IA : portefeuilles EXPÉRIMENTAUX (moteur d'essai isolé) et ARCHIVES adaptatives.
// Consultation seule : jamais additionnés au portefeuille principal, jamais lus par le moteur principal.
function iaExperimentaux(e) {
  const tete = `<div class="card" id="ia-essai"><div class="card-t">${ICON.flask}<span class="grow">Portefeuilles expérimentaux</span><span class="pill sim">isolés</span></div>
    <p class="reason">${esc(e.note || "")}</p>`;
  if (!e.disponible) return `${tete}<p class="mute">${esc(e.raison || "Aucun résultat publié.")}</p></div>`;
  const m = e.mesures || {};
  const ligne = (b) => `<details class="essai-pf"><summary><b>${esc(b.methode)}</b> · ${eur(b.capital)} → ${eur(b.valeur)} <span class="${cls(b.resultat)}">(${Number(b.resultat) > 0 ? "+" : ""}${eur(b.resultat)})</span></summary>
      <div class="row"><span>Trésorerie</span><span>${eur(b.tresorerie)}</span></div>
      <div class="row"><span>Achats / ventes</span><span>${esc(b.achats ?? 0)} / ${esc(b.ventes ?? 0)}</span></div>
      <div class="row"><span>Stops exécutés</span><span>${esc(b.stops_executes ?? 0)}</span></div>
      <div class="row"><span>Frais</span><span>${eur(b.frais_eur)}</span></div>
      <div class="row"><span>Analyses / signaux</span><span>${esc(b.evaluations ?? 0)} / ${esc(b.signaux ?? 0)}</span></div>
      <div class="row"><span>Positions</span><span>${esc((b.positions || []).join(", ") || "aucune")}</span></div>
      <div class="row"><span>Suivi depuis</span><span>${b.depuis_ms ? esc(dateHeure(b.depuis_ms)) : "—"}${b.demarrages ? ` · ${esc(b.demarrages)} démarrage(s)` : ""}</span></div>
      ${b.erreurs ? `<p class="reason warn">${esc(b.erreurs)} erreur(s) confinée(s) à ce portefeuille${b.pause ? " — entrées suspendues" : ""}.</p>` : ""}</details>`;
  return `${tete}<p class="mute">Mis à jour ${e.age_ms != null ? `il y a ${Math.round(e.age_ms / 1000)} s` : "—"}${e.perime ? " · <b class=\"bad\">données anciennes</b>" : ""} · ${esc(m.cycles ?? 0)} cycle(s) · surveillance toutes les ${esc(m.surveillance_s ?? "—")} s · ${esc((e.marches || []).length)} marchés</p>
    ${(e.portefeuilles || []).map(ligne).join("")}
    <p class="reason">Une méthode n'est jamais déclarée rentable sur ces seuls résultats ; elle n'entre dans le moteur principal qu'après validation et décision explicite du propriétaire.</p></div>`;
}
function iaArchives(r) {
  const st = r.archive_statut || {};
  const echec = st.statut === "echec" ? `<p class="warn">⚠ Archivage des portefeuilles adaptatifs en échec (${esc(st.erreur || "")}) : leurs données d'origine sont conservées, nouvelle tentative automatique.</p>` : "";
  if (!(r.archives || []).length) return echec ? `<div class="card">${echec}</div>` : "";
  ui.pfMode = r.mode;
  return `<h2>Archives</h2><div class="card pf-archives">${echec}<p class="reason">Portefeuilles adaptatifs <b>virtuels</b> ${st.statut === "reussi" ? "arrêtés et archivés (archive vérifiée)" : "arrêtés"}${r.archives[0].arrete_ms ? ` le ${esc(dateHeure(r.archives[0].arrete_ms))}` : ""} (PATCH 15). Leurs résultats et leur apprentissage sont conservés ; aucun euro virtuel n'a été transféré au portefeuille principal.</p>
    ${r.archives.map((a) => `<details><summary>${esc(a.nom)} — ${eur(a.valeur_eur)} (${varTxt(a.resultat_eur, a.rendement)}) · ${esc(a.operations ?? 0)} opération(s)</summary>${detailPf(a)}</details>`).join("")}</div>`;
}

// ---------------------------------------------------------------- PATCH 14.1 : historique des investissements
// Par portefeuille (comptabilités séparées) : onglets « Achats en cours » / « Vendus », filtres de période, bilan,
// pagination progressive (20 par page) et fiche détaillée. Chaque bloc se met à jour SEUL (aucun re-rendu de la page).
const INV_PER = [["aujourdhui", "Aujourd'hui"], ["24h", "24 h"], ["7j", "7 jours"], ["30j", "30 jours"], ["tout", "Tout"]];
const INV = {};   // cle -> { onglet, periode, positions, total, suivant, page, bilan, compteurs, ouvert, fiches }
const nomCrypto = (mk) => { const b = baseOf(mk); return (NOMS && NOMS[b]) || b; };
const duree = (ms) => { if (ms === null || ms === undefined) return "—"; const m = Math.round(ms / 60_000);
  return m < 60 ? `${m} min` : m < 1440 ? `${Math.floor(m / 60)} h ${String(m % 60).padStart(2, "0")} min` : `${Math.floor(m / 1440)} j ${Math.floor((m % 1440) / 60)} h`; };
const dh = (t) => (t ? new Date(t).toLocaleString("fr-FR", { timeZone: "Europe/Paris", day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" }).replace(" ", " à ").replace(":", "h") : "non enregistrée");
const qteFmt = (q) => (q === null || q === undefined ? "—" : Number(q).toLocaleString("fr-FR", { maximumFractionDigits: 8 }));
const NATURE = { ouverture: "Achat", renfort: "Achat (renfort)", vente_partielle: "Vente partielle", vente_complete: "Vente totale" };
function invEtat(cle) { return (INV[cle] ||= { onglet: "en_cours", periode: "tout", positions: [], page: -1, ouvert: null, fiches: {} }); }
async function invCharger(cle, plus = false) {
  const st = invEtat(cle), page = plus ? st.page + 1 : 0;
  const r = await api(`/api/historique?portefeuille=${encodeURIComponent(cle)}&onglet=${st.onglet}&periode=${st.periode}&page=${page}`);
  if (r.onglet !== st.onglet || r.periode !== st.periode) return;      // réponse d'un filtre déjà quitté
  const vus = new Set(plus ? st.positions.map((x) => x.id) : []);
  st.positions = (plus ? st.positions : []).concat((r.positions || []).filter((x) => !vus.has(x.id)));   // aucun doublon
  Object.assign(st, { page, total: r.total, suivant: r.suivant, bilan: r.bilan, bilanTheses: r.bilan_theses, compteurs: r.compteurs, erreur: null });
}
function invLigne(cle, x) {
  const vendu = x.statut === "vendu", res = vendu ? x.resultat_net_eur : x.resultat_latent_eur, rend = vendu ? x.rendement : x.rendement_latent;
  const ouvert = invEtat(cle).ouvert === x.id;
  return `<div class="card inv-item${ouvert ? " on" : ""}" id="inv-${esc(cle)}-${esc(x.id)}">
    <button type="button" class="inv-tete" data-inv-ouvrir="${esc(cle)}" data-id="${esc(x.id)}" aria-expanded="${ouvert}">
      ${coin(x.marche)}<div class="grow"><b>${esc(nomCrypto(x.marche))}</b><span class="mute">${vendu ? `Vendu · ${dh(x.cloture_ms)}` : `Acheté · ${dh(x.ouverture_ms)}`}${x.ventes_partielles ? ` · ${x.ventes_partielles} vente${x.ventes_partielles > 1 ? "s" : ""} partielle${x.ventes_partielles > 1 ? "s" : ""}` : ""}${x.achats > 1 ? ` · ${x.achats} achats` : ""}</span></div>
      <div class="amt"><b class="${cls(res)}">${res === null || res === undefined ? "—" : `${Number(res) > 0 ? "+" : ""}${eur(res)}`}</b><div class="${cls(res)}">${spct(rend)}</div></div>${ICON.chevron}</button>
    ${vendu ? `<div class="inv-l"><span>Investi ${eur(x.investi_eur)}</span><span>Récupéré ${eur(x.recupere_eur)}</span></div>`
      : `<div class="inv-l"><span>Investi ${eur(x.investi_eur)}</span><span>Valeur actuelle ${eur(x.valeur_actuelle_eur)}</span></div>`}
    ${ouvert ? `<div class="inv-fiche">${invEtat(cle).fiches[x.id] || `<p class="mute">Chargement de la fiche…</p>`}</div>` : ""}
  </div>`;
}
function invGraphe(g) {
  const W = 300, H = 120, pts = (g.points || []).map((x) => [Number(x[0]), Number(x[1])]);
  const mk = (g.marqueurs || []).map((m) => ({ t: Number(m.ts), v: Number(m.prix), s: m.sens }));
  const all = [...pts.map(([t, v]) => ({ t, v })), ...mk];
  if (all.length < 1) return "";
  const t0 = Math.min(...all.map((a) => a.t)), t1 = Math.max(...all.map((a) => a.t)), v0 = Math.min(...all.map((a) => a.v)), v1 = Math.max(...all.map((a) => a.v));
  const X = (t) => Math.round(((t - t0) / (t1 - t0 || 1)) * (W - 12) * 10) / 10 + 6, Y = (v) => Math.round((H - 10 - ((v - v0) / (v1 - v0 || 1)) * (H - 20)) * 10) / 10;
  const line = pts.length >= 2 ? cheminMonotone(pts.map(([t, v]) => [X(t), Y(v)])) : "";
  return `<svg class="inv-svg" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" role="img" aria-label="cours et exécutions">
    ${line ? `<path d="${line}" fill="none" stroke="var(--mute)" stroke-width="1.6" vector-effect="non-scaling-stroke"/>` : ""}
    ${mk.map((m) => `<circle cx="${X(m.t)}" cy="${Y(m.v)}" r="4.5" fill="${m.s === "achat" ? "#34d399" : "#f87171"}" stroke="var(--card)" stroke-width="1.5" vector-effect="non-scaling-stroke"/>`).join("")}</svg>
    <div class="inv-legende"><span><i style="background:#34d399"></i>achat</span><span><i style="background:#f87171"></i>vente</span><span class="mute">${esc(g.source || g.note || "")}</span></div>`;
}
function invFiche(r) {
  const p = r.position, vendu = p.statut === "vendu";
  const ligne = (l, v, c = "") => `<div class="row"><span>${l}</span><b class="${c}">${v}</b></div>`;
  return `${invGraphe(r.graphique)}
    ${ligne("Date d'achat", esc(dh(p.ouverture_ms)))}${vendu ? ligne("Date de vente", esc(dh(p.cloture_ms))) : ""}
    ${ligne("Durée de détention", esc(duree(vendu ? p.duree_ms : p.ouverture_ms ? Date.now() - p.ouverture_ms : null)))}
    ${ligne("Quantité achetée", qteFmt(p.quantite_achetee))}${p.quantite_vendue && Number(p.quantite_vendue) ? ligne("Quantité vendue", qteFmt(p.quantite_vendue)) : ""}
    ${!vendu && Number(p.quantite_vendue) ? ligne("Quantité restante", qteFmt(p.quantite_restante)) : ""}
    ${ligne("Prix d'achat moyen", prixFmt(p.prix_achat_moyen))}${p.prix_vente_moyen ? ligne("Prix de revente moyen", prixFmt(p.prix_vente_moyen)) : ""}
    ${!vendu ? ligne("Cours actuel", p.prix_actuel ? prixFmt(p.prix_actuel) : "non disponible") : ""}
    ${ligne("Investissement initial (hors frais)", eur(p.investi_eur))}
    ${vendu ? ligne("Montant récupéré avant frais", eur(p.recupere_eur)) : ligne("Valeur actuelle", eur(p.valeur_actuelle_eur))}
    ${ligne("Frais d'achat", eur(p.frais_achat_eur))}${Number(p.frais_vente_eur) || vendu ? ligne("Frais de vente", eur(p.frais_vente_eur)) : ""}
    ${!vendu && Number(p.quantite_vendue) ? ligne("Résultat réalisé (ventes partielles)", eur(p.resultat_realise_eur), cls(p.resultat_realise_eur)) : ""}
    <div class="inv-net">${ligne(vendu ? "Bénéfice net (après frais)" : "Résultat latent", `${Number(vendu ? p.resultat_net_eur : p.resultat_latent_eur) > 0 ? "+" : ""}${eur(vendu ? p.resultat_net_eur : p.resultat_latent_eur)} · ${spct(vendu ? p.rendement : p.rendement_latent)}`, cls(vendu ? p.resultat_net_eur : p.resultat_latent_eur))}</div>
    ${!vendu ? `<p class="mute">Latent : valeur au cours actuel moins le coût d'achat (frais d'achat inclus), hors frais de vente à venir.</p>` : ""}
    ${ligne("Stratégie", esc(p.strategie || "non enregistrée"))}${p.configuration ? ligne("Configuration", esc(`${p.configuration}${p.regime ? ` · régime ${p.regime}` : ""}`)) : ""}
    <h3>Opérations</h3>
    ${(p.executions || []).map((e) => `<div class="inv-op"><div class="row"><span class="${e.sens === "achat" ? "good" : "bad"}">${esc(NATURE[e.nature] || e.sens)}</span><span>${esc(dh(e.ts))}</span></div>
      <div class="mute">${qteFmt(e.quantite)} à ${prixFmt(e.prix)} · ${eur(e.montant_eur)} · frais ${eur(e.frais_eur)}</div>
      <div class="mute">Raison : ${e.raisons && e.raisons.length ? esc(e.raisons.join(" ; ")) : "non enregistrée"}</div></div>`).join("")}
    ${p.these ? theseHtml(p.these) : ""}
    ${p.note ? `<p class="reason warn">${esc(p.note)}</p>` : ""}`;
}
// PATCH 15 — thèse enregistrée AVANT l'achat et comparaison avec le résultat réel (information, jamais une promesse)
function theseHtml(t) {
  const pv = t.prevision || {}, r = t.resultat;
  const l = (k, v) => `<div class="row"><span>${k}</span><b>${v}</b></div>`;
  return `<h3>Thèse d'investissement</h3>
    ${l("Horizon", esc(pv.horizon || "—"))}${l("Espérance nette prévue", spct(pv.esperance_nette))}
    ${l("Fourchette prévue (10 % – 90 %)", `${spct(pv.scenario_defavorable)} … ${spct(pv.scenario_favorable)}`)}
    ${l("Durée estimée", pv.duree_estimee_h === null || pv.duree_estimee_h === undefined ? "—" : `${Number(pv.duree_estimee_h).toFixed(0)} h`)}
    ${pv.invalidation_prix ? l("Prix d'invalidation", prixFmt(pv.invalidation_prix)) : ""}
    ${r ? `${l("Résultat réel", spct(r.rendement_net))}${l("Comparaison", esc(t.lecture || "—"))}${r.duree_h !== null ? l("Durée réelle", `${Number(r.duree_h).toFixed(0)} h`) : ""}` : `<p class="mute">${esc(t.note || "")}</p>`}
    <p class="mute">${esc(pv.statut || "")}</p>`;
}
// PATCH 15 (contre-expertise) — onglet IA : analyse, apprentissage, stratégies étudiées et rejetées, résultats démontrés
function iaRecherche(r) {
  const e = r.etudes || {}, an = r.analyse || {}, ms = Object.entries(an.marches || {});
  const ST = { ok: "ok", echec: "inc", info: "sim" };
  return `<div class="card"><div class="card-t">${ICON.robot}<span class="grow">Ce que le robot analyse</span></div>
      <p class="mute">Chaîne de décision en 12 étapes, chaque heure, ${ms.length} marché(s)${an.ts ? ` · ${esc(relTime(an.ts))}` : ""}. Stratégies autorisées à investir : <b>${(r.strategies_autorisees || []).length ? esc(r.strategies_autorisees.join(", ")) : "aucune"}</b>.</p>
      ${ms.slice(0, 6).map(([m, x]) => `<details><summary><b>${esc(m)}</b> — ${esc(x.conclusion || "")}</summary>
        ${(x.etapes || []).map((t) => `<div class="row"><span>${esc(t.etape)}. ${esc(t.nom)}</span><span class="pill ${ST[t.statut] || "sim"}">${esc(t.statut)}</span></div><p class="reason">${esc(t.detail)}</p>`).join("")}</details>`).join("") || `<p class="mute">Première analyse à la prochaine bougie horaire.</p>`}</div>
    <div class="card"><div class="card-t">${ICON.layers}<span class="grow">Ce qu'il apprend (sans capital engagé)</span></div>
      <p class="mute">${esc(r.observations.total)} opportunité(s) observée(s), ${esc(r.observations.avec_issue)} avec une issue mesurée, ${esc(r.observations.refusees)} refusée(s).</p>
      ${(r.apprentissage || []).slice(0, 12).map((a) => `<div class="row"><span>${esc(a.strategie)} · ${esc(a.regime)}</span><span>${esc(a.observations)} obs. · <b class="${cls(a.esperance_nette)}">${spct(a.esperance_nette)}</b> net${a.part_gagnante_sans_frais !== null ? ` · ${pct(a.part_gagnante_sans_frais)} gagnantes avant frais` : ""}</span></div>`).join("") || `<p class="mute">Pas encore d'issue mesurée.</p>`}</div>
    ${e.conclusion ? `<div class="card"><div class="card-t">${ICON.flask}<span class="grow">Résultats réellement démontrés</span></div>
      <p><b>${esc(e.conclusion)}</b></p><p class="mute">${esc(e.source || "")} · ${esc(e.date || "")} · ${esc(e.essais_cumules ?? "—")} essais cumulés</p>
      ${(e.strategies || []).map((x) => `<div class="row"><span>${esc(x.nom)}</span><span class="pill ${x.statut === "prometteuse" ? "ok" : "pause"}">${esc(x.statut)}</span></div><p class="reason">${esc(x.raison)}</p>`).join("")}
      ${(e.recherches_en_cours || []).length ? `<h3>Recherches en cours</h3><ul class="why">${e.recherches_en_cours.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>` : ""}</div>` : ""}
    <p class="reason">${esc(r.note || "")}</p>`;
}
function invHtml(cle) {
  const st = invEtat(cle), b = st.bilan || {}, c = st.compteurs || {};
  if (st.erreur) return `<p class="bad">${esc(st.erreur)}</p>`;
  const vendus = st.onglet === "vendus";
  return `<div class="inv-onglets" role="tablist">
      <button type="button" role="tab" class="${!vendus ? "on" : ""}" data-inv-onglet="${esc(cle)}" data-v="en_cours" aria-selected="${!vendus}">Achats en cours${c.en_cours !== undefined ? ` (${c.en_cours})` : ""}</button>
      <button type="button" role="tab" class="${vendus ? "on" : ""}" data-inv-onglet="${esc(cle)}" data-v="vendus" aria-selected="${vendus}">Vendus${c.vendus !== undefined ? ` (${c.vendus})` : ""}</button></div>
    <p class="inv-titre mute">${vendus ? "Historique des transactions (positions vendues)" : "Cryptomonnaies détenues"}</p>
    <div class="inv-filtres">${INV_PER.map(([k, l]) => `<button type="button" class="${k === st.periode ? "on" : ""}" data-inv-periode="${esc(cle)}" data-v="${k}">${l}</button>`).join("")}</div>
    ${vendus ? `<div class="inv-bilan">
      <div><span class="mute">Bénéfice net réalisé</span><b class="${cls(b.benefice_net_eur)}">${b.benefice_net_eur === undefined ? "—" : `${Number(b.benefice_net_eur) > 0 ? "+" : ""}${eur(b.benefice_net_eur)}`}</b></div>
      <div><span class="mute">Positions clôturées</span><b>${b.clotures ?? "—"}</b></div>
      <div><span class="mute">Gagnantes / perdantes</span><b><span class="good">${b.gagnantes ?? 0}</span> / <span class="bad">${b.perdantes ?? 0}</span></b></div>
      <div><span class="mute">Réussite</span><b>${b.taux_reussite === null || b.taux_reussite === undefined ? "—" : pct(b.taux_reussite)}</b></div>
      <div><span class="mute">Frais cumulés</span><b>${eur(b.frais_eur)}</b></div>
      ${b.non_calculables ? `<div><span class="mute">Non calculables</span><b>${b.non_calculables}</b></div>` : ""}</div>
      ${st.bilanTheses && st.bilanTheses.theses_cloturees ? `<p class="reason">Thèses : ${esc(st.bilanTheses.conclusion || "")}${st.bilanTheses.part_dans_l_intervalle !== null ? ` (${pct(st.bilanTheses.part_dans_l_intervalle)} des résultats dans la fourchette prévue ; attendu ≈ 80 %)` : ""}</p>` : ""}` : ""}
    ${st.page < 0 ? `<p class="mute">Chargement…</p>` : st.positions.length ? st.positions.map((x) => invLigne(cle, x)).join("")
      : `<p class="mute">${vendus ? "Aucune position vendue" : "Aucun achat en cours"} sur cette période.</p>`}
    ${st.suivant ? `<button type="button" class="btn" data-inv-plus="${esc(cle)}">Afficher plus (${st.positions.length} sur ${st.total})</button>` : ""}`;
}
function invMaj(cle) { const el = document.querySelector(`[data-inv="${cle}"]`); if (el) { el.innerHTML = invHtml(cle); bindInv(el); } }
async function invAction(cle, f) {
  try { await f(); } catch (e) { invEtat(cle).erreur = `Historique indisponible : ${e.message || e}`; }
  invMaj(cle);
}
function bindInv(root) {
  root.querySelectorAll("[data-inv-onglet]").forEach((b) => { b.onclick = () => { const st = invEtat(b.dataset.invOnglet); st.onglet = b.dataset.v; st.page = -1; st.ouvert = null; invMaj(b.dataset.invOnglet); invAction(b.dataset.invOnglet, () => invCharger(b.dataset.invOnglet)); }; });
  root.querySelectorAll("[data-inv-periode]").forEach((b) => { b.onclick = () => { const st = invEtat(b.dataset.invPeriode); st.periode = b.dataset.v; st.page = -1; st.ouvert = null; invMaj(b.dataset.invPeriode); invAction(b.dataset.invPeriode, () => invCharger(b.dataset.invPeriode)); }; });
  root.querySelectorAll("[data-inv-plus]").forEach((b) => { b.onclick = () => { b.disabled = true; invAction(b.dataset.invPlus, () => invCharger(b.dataset.invPlus, true)); }; });
  root.querySelectorAll("[data-inv-ouvrir]").forEach((b) => { b.onclick = () => {
    const cle = b.dataset.invOuvrir, id = b.dataset.id, st = invEtat(cle);
    st.ouvert = st.ouvert === id ? null : id;
    invMaj(cle);
    if (st.ouvert && !st.fiches[id]) {
      api(`/api/historique/${encodeURIComponent(cle)}/${encodeURIComponent(id)}`)
        .then((r) => { st.fiches[id] = invFiche(r); }).catch((e) => { st.fiches[id] = `<p class="bad">Fiche indisponible : ${esc(e.message || e)}</p>`; })
        .finally(() => invMaj(cle));
    }
  }; });
}
function bindInvTous() {
  document.querySelectorAll("[data-inv]").forEach((el) => {
    const cle = el.dataset.inv, st = invEtat(cle);
    el.innerHTML = invHtml(cle); bindInv(el);
    if (st.page < 0) invAction(cle, () => invCharger(cle));
  });
}

// ---------------------------------------------------------------- vues
const views = {
  // PATCH 30 — bilan quotidien (Europe/Paris), dossier vidéo TikTok, copie pour Claude et export
  async bilan() {
    const liste = await api("/api/bilans");
    const jours = [...(liste.provisoire ? [liste.provisoire.jour] : []), ...(liste.finaux || []).map((x) => x.jour)];
    if (!jours.length) {
      return `<div class="pos-top"><button class="icon-btn" data-goto="accueil" aria-label="Retour">${ICON.back}</button><h1>Bilan du jour</h1><span></span></div>
      <div class="card"><p class="mute">Le moteur n'a pas encore publié de bilan (premier calcul quelques minutes après la mise à jour, puis toutes les 5 min). Aucun bilan n'est reconstitué pour les journées antérieures.</p></div>`;
    }
    if (!ui.bqJour || !jours.includes(ui.bqJour)) ui.bqJour = jours[0];
    const r = await api(`/api/bilans/${encodeURIComponent(ui.bqJour)}`);
    ui.bq = r;
    return htmlBilan({ ...r, ouvert: !!ui.bqOuvert }, liste, { esc, ICON });
  },
  // PATCH 21 — surveillance des baleines : gros ordres exécutés et murs du carnet, données PUBLIQUES de Bitvavo publiées
  // par le moteur ; aucune identité, aucune estimation inventée. Le filtre expérimental n'agit qu'en simulation.
  async baleines() {
    const r = await api("/api/baleines");
    const now = r.maintenant_ms || Date.now();
    const ETAT = { accumulation: ["ok", "accumulation"], distribution: ["bad", "distribution"], neutre: ["sim", "neutre"], insuffisant: ["inc", "données insuffisantes"] };
    const TYPE = { ordre_baleine: "Gros ordre exécuté", mur_apparu: "Mur apparu", mur_retire: "Mur retiré avant d'être atteint", mur_consomme: "Mur atteint par le prix" };
    const modes = [["observation", "Observation"], ["filtre_simulation", "Filtre (simulation)"], ["arret", "Arrêt"]];
    const fen = (f) => f ? `${eur(f.achat_eur)} / ${eur(f.vente_eur)} · solde <b class="${cls(f.solde_eur)}">${eur(f.solde_eur)}</b>${f.part_volume != null ? ` · ${esc(pc(f.part_volume))} du volume` : ""}` : "—";
    const marches = (r.marches || []).slice(0, 25);
    const evs = (r.evenements || []).slice(0, 60);
    const dec = (r.decisions || []).slice(0, 30);
    const pr = r.parametres || {};
    const pc = (x, d = 1) => `${(x * 100).toLocaleString("fr-FR", { minimumFractionDigits: d, maximumFractionDigits: d })} %`;
    return `<h1>Baleines</h1>
    <div class="card"><div class="card-t">${ICON.whale}<span class="grow">Surveillance des gros ordres</span><span class="pill inc">expérimental</span></div>
      <div class="seg" id="baleines-mode">${modes.map(([k, l]) => `<button class="btn ${r.mode === k ? "primary" : ""}" data-baleines-mode="${k}">${l}</button>`).join("")}</div>
      <p class="reason"><b>Observation</b> (par défaut) : le contexte des baleines est enregistré avec chaque décision d'achat, sans aucun effet. <b>Filtre (simulation)</b> : un achat de la SIMULATION est refusé si le marché est en distribution sur 1 h. Le filtre ne peut que refuser : il ne déclenche ni n'agrandit jamais un achat. <b>Le mode réel n'est jamais concerné.</b></p>
      <div class="row"><span>Transactions publiques analysées</span><b>${esc(r.transactions_recues ?? "—")}</b></div>
      <div class="row"><span>Ordres reconstitués</span><b>${esc(r.ordres_regroupes ?? "—")}</b></div>
      <div class="row"><span>Marchés suivis</span><b>${esc(r.marches_suivis ?? "—")}</b></div>
      <p class="mute">${r.publie && r.ts ? `Publié ${esc(relTime(r.ts))} par le moteur.` : "Le moteur n'a pas encore publié de surveillance (flux WebSocket en attente)."}</p></div>
    <div class="card"><div class="card-t">${ICON.markets}<span class="grow">Pression des baleines par marché</span></div>
      <p class="reason">Achats / ventes des gros ordres (≥ ${esc(pc(pr.quantile || 0.995).replace(" %", ""))}e centile du marché et ≥ ${eur(pr.plancher_eur || 10000)}). État sur 1 h : accumulation ou distribution si le solde dépasse ${esc(pc(pr.etat_part || 0.6, 0))} du volume des baleines, avec au moins ${esc(pr.etat_min_ordres || 3)} ordres. Hypothèse non validée.</p>
      ${marches.length ? marches.map((m) => { const h = (m.fenetres || {})["1h"] || {}; const e = ETAT[h.etat] || ["inc", h.etat || "—"];
        return `<div class="radar-item"><div class="row"><span><b>${esc(m.marche)}</b></span><span class="pill ${e[0]}">${esc(e[1])}</span></div>
        <div class="bal-f"><span>15 min</span><span>${fen((m.fenetres || {})["15min"])}</span></div>
        <div class="bal-f"><span>1 h</span><span>${fen(h)}</span></div>
        <div class="bal-f"><span>24 h</span><span>${fen((m.fenetres || {})["24h"])}</span></div>
        <div class="bal-f"><span>Seuil</span><span>${eur(m.seuil_eur)} ${m.seuil_calibre ? "(calibré)" : "(en apprentissage)"} · plus gros ordre ${eur(m.plus_gros_ordre_eur)}</span></div>
        ${(m.murs || []).length ? `<ul class="why">${m.murs.map((w) => `<li>Mur ${w.cote === "achat" ? "acheteur" : "vendeur"} ${eur(w.eur)} à ${esc(Number(w.prix).toLocaleString("fr-FR", { maximumFractionDigits: 8 }))} (${w.distance != null ? esc(pc(w.distance, 2)) : "—"}), depuis ${esc(w.duree_s)} s</li>`).join("")}</ul>` : ""}</div>`; }).join("")
        : `<p class="mute">Aucun gros ordre ni mur détecté pour l'instant.</p>`}</div>
    <div class="card"><div class="card-t">${ICON.swap}<span class="grow">Journal des baleines</span></div>
      ${evs.length ? evs.map((x) => `<div class="row"><span><b>${esc(x.marche)}</b> · ${esc(TYPE[x.type] || x.type)} · ${x.cote === "achat" ? "achat" : "vente"}<br><span class="mute">${paris(x.ts)}${x.transactions ? ` · ${esc(x.transactions)} transactions` : ""}${x.duree_s ? ` · présent ${esc(x.duree_s)} s` : ""}</span></span><b class="${x.cote === "achat" ? "good" : "bad"}">${eur(x.eur)}</b></div>`).join("")
        : `<p class="mute">Journal vide : aucun événement depuis la mise en service.</p>`}</div>
    <div class="card"><div class="card-t">${ICON.robot}<span class="grow">Décisions du robot comparées</span></div>
      <p class="reason">Achats proposés par le robot sur un marché en distribution : en observation, ils ne sont PAS refusés (le fait est seulement noté pour comparer ensuite) ; en filtre, seuls ceux de la simulation sont refusés.</p>
      ${dec.length ? dec.map((d) => `<div class="row"><span><b>${esc(d.marche)}</b> · ${esc(d.mode_decision === "real" ? "réel" : "simulation")}<br><span class="mute">${paris(d.ts)} · solde 1 h ${eur(d.solde_1h_eur)} · ${esc(d.ordres_1h)} ordres</span></span><span class="pill ${d.refuse ? "bad" : "inc"}">${d.refuse ? "refusé" : "noté seulement"}</span></div>`).join("")
        : `<p class="mute">Aucun achat proposé sur un marché en distribution pour l'instant.</p>`}</div>
    <div class="card"><div class="card-t">${ICON.info}<span class="grow">Limites</span></div>
      <ul class="why">${(r.limites || ["Données publiques de Bitvavo seulement : aucune identité ni portefeuille."]).map((x) => `<li>${esc(x)}</li>`).join("")}</ul></div>`;
  },
  // PATCH 14 — Opportunity Radar : données RÉELLES du service radar (API publiques des plateformes, actualités) et journal
  // de la stratégie événementielle ; aucune estimation inventée (« non disponible » / « indéterminé » sinon).
  async radar() {
    const r = await api("/api/radar");
    const rd = r.radar || {}, ev = r.evenementiel || {}, hf = (r.haute_frequence || {}).mesures || {}, now = r.maintenant_ms || Date.now();
    const rebours = (t) => { if (!t) return "date non annoncée"; const d = t - now; if (d <= 0) return "lancé"; const h = Math.floor(d / 36e5), mn = Math.floor((d % 36e5) / 6e4); return `dans ${h} h ${mn} min`; };
    const FI = { officielle: ["ok", "officielle"], presse: ["sim", "presse"], rumeur: ["inc", "rumeur"] };
    const cot = (rd.cotations || []).slice(0, 40);
    const ops = r.opportunites || [];
    const perf = ev.performance || {};
    const modes = [["observation", "Observation"], ["simulation", "Simulation"], ["arret", "Arrêt"]];
    const ad = r.adaptatif || {};
    const DEC = { acheter: ["ok", "acheter"], attendre: ["inc", "attendre (en euros)"], racheter: ["ok", "racheter"], vendre: ["bad", "vendre"], conserver: ["sim", "conserver"] };
    const REG = { haussier: "haussier", baissier: "baissier", lateral: "latéral", volatil: "fortement volatil", peu_liquide: "peu liquide", retournement: "retournement potentiel", inconnu: "indéterminé" };
    const adCard = `<div class="card"><div class="card-t">${ICON.robot}<span class="grow">Trading adaptatif</span><span class="pill inc">expérimental</span></div>
      <p class="reason">${esc(ad.statut || "Observation : aucune décision active, aucun ordre.")} Cycle : acheter → conserver → vendre → attendre en euros → racheter, seulement si l'espérance nette après frais, spread et glissement est positive.</p>
      ${Object.entries(ad.portefeuilles || {}).map(([k, p]) => `<div class="row"><span>Portefeuille virtuel ${esc(k)} €</span><b class="${cls(p.resultat_realise_eur)}">${eur(p.resultat_realise_eur)} · ${esc(p.operations)} op. · ${esc(Object.keys(p.positions || {}).length)} en cours</b></div>`).join("")}
      ${Object.entries(ad.marches || {}).slice(0, 12).map(([m, x]) => `<div class="radar-item"><div class="row"><span><b>${esc(m)}</b> · ${esc(REG[x.regime] || x.statut || "—")}</span><span class="pill ${(DEC[x.decision] || ["sim"])[0]}">${esc((DEC[x.decision] || [0, x.decision || x.statut])[1])}</span></div>
        ${x.raisons ? `<ul class="why">${x.raisons.map((y) => `<li>${esc(y)}</li>`).join("")}</ul>` : `<p class="mute">${esc(x.raison || "")}</p>`}
        ${x.esperance && x.esperance.moyenne != null ? `<p class="mute">Rentabilité nette estimée (passé, ${esc(x.esperance.n)} cas) : ${esc((x.esperance.moyenne * 100).toFixed(2))} % · coût aller-retour ${esc(((x.cout_aller_retour || 0) * 100).toFixed(2))} %</p>` : ""}</div>`).join("") || `<p class="mute">Analyse en cours de démarrage.</p>`}
      ${(ad.donnees_insuffisantes || []).length ? `<p class="mute">Données insuffisantes : ${esc(ad.donnees_insuffisantes.join(", "))}</p>` : ""}</div>`;
    return `<div class="pos-top"><button class="icon-btn" data-goto="ia" aria-label="Retour">${ICON.back}</button><h1>Trading adaptatif</h1><span></span></div>
    ${adCard}
    <div class="card"><div class="card-t">${ICON.robot}<span class="grow">Stratégie événementielle</span></div>
      <div class="seg" id="radar-mode">${modes.map(([k, l]) => `<button class="btn ${r.mode === k ? "primary" : ""}" data-radar-mode="${k}">${l}</button>`).join("")}</div>
      ${modeEvenementiel(r.mode, ev.mode)}
      <div class="row"><span>Budget réservé (isolé des autres stratégies)</span><b>${eur(ev.budget_eur)}</b></div>
      <div class="row"><span>Engagé</span><b>${eur(ev.engage_eur)}</b></div>
      <div class="row"><span>Opérations clôturées</span><b>${esc(perf.operations ?? 0)} (${esc(perf.gagnantes ?? 0)} gagnantes)</b></div>
      <div class="row"><span>Résultat net (frais et glissement inclus)</span><b class="${cls(perf.resultat_net_eur)}">${eur(perf.resultat_net_eur)}</b></div>
      <p class="mute">${esc(perf.note || "")}</p>
      ${Object.keys(ev.surveillance || {}).length ? `<h3>Surveillance renforcée</h3>${Object.entries(ev.surveillance).map(([m, x]) => `<div class="row"><span><b>${esc(m)}</b><br><span class="mute">${esc(x.raison)} · ${esc(x.source)}</span></span><span class="mute">jusqu'au ${paris(x.jusqu_ms)}</span></div>`).join("")}` : `<p class="mute">Aucun marché sous surveillance renforcée pour l'instant.</p>`}</div>
    <div class="card"><div class="card-t">${ICON.robot}<span class="grow">Entrées anticipées (observation)</span></div>
      <p class="reason">Trois méthodes testées à la seconde, sans aucun ordre : avant l'accélération, au début d'une accélération confirmée, après un premier repli. Aucune n'est validée : leur taille réelle est nulle.</p>
      ${[["anticipee", "Avant l'accélération"], ["acceleration", "Accélération confirmée"], ["repli_reprise", "Repli puis reprise"]].map(([k, l]) => { const a = (r.anticipation || {})[k] || {}; return `<div class="row"><span>${l}</span><b>${esc(a.operations ?? 0)} op. · ${a.rendement_net_moyen == null ? "—" : esc((a.rendement_net_moyen * 100).toFixed(2)) + " %"}</b></div>`; }).join("")}</div>
    <div class="card"><div class="card-t">${ICON.robot}<span class="grow">Sorties dynamiques (observation)</span></div>
      <p class="reason">Chaque position est réévaluée chaque seconde (pression, élan, carnet, tendances). Aucune vente n'est exécutée : les décisions sont comparées aux règles actuelles avant toute activation.</p>
      ${Object.entries((r.sorties_dynamiques || {}).positions_suivies || {}).map(([k, x]) => `<div class="row"><span>${esc(k.split("|")[1])}</span><b>${esc({ conserver: "conserver", patienter: "patienter", remonter_stop: "stop remonté", reduire: "réduire", vendre: "vendre" }[x.decision] || "—")}</b></div>`).join("") || `<p class="mute">Aucune position suivie.</p>`}
      <div class="row"><span>Comparaisons terminées</span><b>${esc((r.sorties_dynamiques || {}).comparaisons ?? 0)}</b></div>
      <div class="row"><span>Exposition globale (recommandation)</span><b>${esc(((r.sorties_dynamiques || {}).exposition || {}).recommandation || "—")}</b></div>
      <div class="row"><span>Surveillance après vente (rachat observé)</span><b>${esc(((r.sorties_dynamiques || {}).surveillance_apres_vente || []).join(", ") || "aucune")}</b></div></div>
    <div class="card"><div class="card-t">${ICON.target}<span class="grow">Cotations détectées</span></div>
      ${cot.length ? cot.map((c) => `<div class="radar-item"><div class="row"><span><b>${esc(c.symbole)}</b> · ${esc(c.plateforme)} · ${esc({ nouvelle: "nouvelle cotation", imminente: "pré-ouverture", annonce: "annonce" }[c.type] || c.type)}</span><span class="pill ${(FI[c.fiabilite] || ["sim"])[0]}">${esc((FI[c.fiabilite] || [0, c.fiabilite])[1])}</span></div>
        <div class="row mute"><span>${esc(rebours(c.lancement_ms))} · détecté ${paris(c.detecte_ms)}</span><span>${c.disponible_bitvavo ? "disponible sur Bitvavo" : "non négociable sur Bitvavo"}</span></div>
        <div class="row mute"><span>Risque ${esc(c.risque)}/100 · confiance ${esc(c.confiance)}/100 (expérimental)</span><span>potentiel ${esc(c.potentiel)} (incertitude ${esc(c.incertitude)})</span></div>
        <ul class="why">${(c.raisons || []).map((x) => `<li>${esc(x)}</li>`).join("")}</ul>
        ${c.url && safeHttps(c.url) ? `<a class="link" href="${esc(c.url)}" target="_blank" rel="noopener noreferrer nofollow"><span>Source : ${esc(c.source)}</span>${ICON.external}</a>` : `<p class="mute">Source : ${esc(c.source)}</p>`}</div>`).join("")
        : `<p class="mute">${rd.genere_ms ? "Aucune nouvelle cotation détectée depuis la mise en service du radar (les marchés existants servent de référence)." : "Le radar n'a pas encore publié de données (service des actualités)."}</p>`}
      ${rd.sources ? `<p class="reason">Sources : ${Object.entries(rd.sources).map(([k, v]) => `${esc(k)} ${v.ok ? "✔" : "✖"}`).join(" · ")}${rd.genere_ms ? ` · mis à jour ${esc(relTime(rd.genere_ms))}` : ""}</p>` : ""}
      ${(rd.non_disponible || []).length ? `<p class="mute">Non disponible : ${esc(rd.non_disponible.join(" ; "))}.</p>` : ""}</div>
    <div class="card"><div class="card-t">${ICON.swap}<span class="grow">Historique des opportunités</span></div>
      ${ops.length ? ops.slice(0, 40).map((o) => `<div class="row"><span><b>${esc(o.marche)}</b> · ${esc({ ouverte: "exploitée", non_exploitee: "non exploitée", close: "clôturée", vente_partielle: "vente partielle" }[o.statut] || o.statut)} · ${esc(o.mode || "")}<br><span class="mute">${paris(o.ts)} · ${esc((o.raisons || []).slice(0, 2).join(" ; "))}</span></span><b class="${cls(o.resultat_eur)}">${o.resultat_eur !== null && o.resultat_eur !== undefined ? eur(o.resultat_eur) : ""}</b></div>`).join("") : `<p class="mute">Aucune opportunité enregistrée pour l'instant.</p>`}</div>
    <div class="card"><div class="card-t">${ICON.server}<span class="grow">Analyse à la seconde</span></div>
      <div class="row"><span>Marchés analysés chaque seconde</span><b>${esc(hf.analyses ?? "—")} / ${esc(hf.marches ?? "—")}</b></div>
      <div class="row"><span>Durée d'une analyse (médiane / p99)</span><b>${esc(hf.duree_ms_mediane ?? "—")} / ${esc(hf.duree_ms_p99 ?? "—")} ms</b></div>
      <div class="row"><span>Délai échange → réception (médian / p95)</span><b>${esc(hf.delai_echange_reception_ms_median ?? "—")} / ${esc(hf.delai_echange_reception_ms_p95 ?? "—")} ms</b></div>
      <div class="row"><span>Transactions reçues (WebSocket)</span><b>${esc(hf.transactions_recues ?? "—")}</b></div>
      <p class="mute">${r.haute_frequence && r.haute_frequence.ts ? `Mesures du ${paris(r.haute_frequence.ts)}.` : "Mesures pas encore publiées par le moteur."}</p></div>`;
  },
  // PATCH 9 — fiche détaillée d'une position (maquette validée) : Graphique, Détails, Analyse, Historique
  async position() {
    const m = ui.pos;
    const [d, pf] = await Promise.all([api(`/api/positions/${encodeURIComponent(m)}`), api("/api/portfolio").catch(() => ({}))]);
    ui.posData = d;
    const row = positionRows(pf).find((r) => r.marche === m);
    const det = (pf.positions_detail || {})[m] || {};
    const g = d.graphique || {}, o = d.ouverture || null, od = (o && o.details) || {};
    const cur = (ui.posDirect && ui.posDirect.prix) || g.prix || pxOf(ui.mkCache, m), avg = Number(det.cout_moyen_eur || 0), qte = Number(det.quantite || 0);
    const actif = !!(row && row.statut === "actif");
    const stopBase = actif ? Number(row.declencheur) : Number((d.meta || {}).stop || od.stop || 0);
    // PATCH 30 : stop appliqué par le moteur = max(stop initial, seuil de sécurisation) — jamais abaissé
    const sgS = (d.securisation || {}), seuilSg = sgS.reglage === "simulation" && sgS.active ? Number(sgS.stop_securise || sgS.seuil || 0) : 0;
    const stopPx = Math.max(stopBase || 0, seuilSg || 0) || 0;
    // PATCH 19 : l'objectif statistique est un rendement NET (frais, écart, glissement déduits). Avant la formule 2,
    // le prix enregistré valait dernier × (1 + net) : il est corrigé ici du coût aller-retour enregistré À L'ACHAT
    // (sinon les frais étaient déduits deux fois). Valeur enregistrée à l'achat, jamais recalculée pendant la détention.
    // PATCH 30 : objectif ramené au PRIX MOYEN D'ACHAT RÉEL (avant : à la dernière clôture connue lors de la décision,
    // parfois sous le prix d'exécution après une hausse rapide -> objectif affiché sous l'entrée, cas PORTAL-EUR)
    const sg = d.securisation || {};
    const objectif = sg.objectif_initial ? (sg.objectif_initial.positif ? sg.objectif_initial.prix : null) : objectifPrix(od);
    const sc = scenarios({ qte, cout: det.cout_eur || (qte && avg ? qte * avg : null), frais: d.frais_taux, stop: stopPx, stopActif: actif, tp: null, objectif });
    const lat = cur && avg ? cur / avg - 1 : null, latEur = cur && qte ? qte * cur - Number(det.cout_eur || 0) : null;
    const tabs = [["graphique", "Graphique"], ["details", "Détails"], ["analyse", "Analyse"], ["historique", "Historique"]];
    const t = ui.posTab || "graphique";
    const age = o ? Math.max(0, Date.now() - o.ts) : null;
    const duree = age === null ? "—" : age < 3600e3 ? `${Math.round(age / 60e3)} min` : age < 86400e3 ? `${(age / 3600e3).toFixed(1).replace(".", ",")} h` : `${(age / 86400e3).toFixed(1).replace(".", ",")} j`;
    // PATCH 19 : une ligne sans icône plaçait son LIBELLÉ dans la colonne de 22 px réservée à l'icône (texte affiché
    // verticalement, une lettre par ligne, sur iPhone) : la colonne reçoit désormais toujours un élément
    const ln = (ic, k, v) => `<div class="drow">${ic || `<i aria-hidden="true"></i>`}<span>${k}</span><b>${v}</b></div>`;
    let body = "";
    if (t === "graphique") {
      // PATCH 18 : courbe du marché (mêmes 11 périodes que la page graphique), niveaux de la position superposés
      const u = ui.posPer || "24h";
      const cd = await courbeDe(m, u).catch(() => ({ disponible: false, note: "courbe momentanément indisponible." }));
      ui.posCourbe = cd;
      if (!cd.disponible) attendreGraphique(m, u, "position");
      body = `${htmlCourbe("p", cd, u, true)}
        <p class="reason">Ligne bleue : prix moyen d'entrée. Rouge : stop ${actif ? "ACTIF chez l'échange" : "visé, NON actif"}${sg.seuil ? " (relevé par la sécurisation des gains, jamais abaissé)" : " (protection contre les pertes)"}. ${objectif ? "Vert : objectif STATISTIQUE (pas un ordre)." : ""} Aucun Take Profit fixe : l'objectif active la sécurisation progressive. Un stop est un niveau de déclenchement, pas un prix d'exécution garanti.</p>`;
    } else if (t === "details") {
      body = `<div class="card dl">
        ${ln(ICON.markets, "Prix d'entrée (moyen)", prixFmt(avg))}${ln(ICON.coins, "Prix actuel", prixFmt(cur))}
        ${ln(ICON.target, "Sortie prévue (Take Profit)", "aucune · sortie dynamique")}
        ${objectif ? ln(ICON.target, "Objectif statistique indicatif (à l'achat, non actif)", prixFmt(objectif)) : ""}
        ${sg.objectif_initial && !sg.objectif_initial.positif ? ln(ICON.target, "Objectif initial", `<span class="mute">${esc(sg.objectif_initial.note)}</span>`) : ""}
        ${ln(ICON.shield, "Stop Loss initial (protection contre les pertes)", sg.stop_initial ? prixFmt(Number(sg.stop_initial)) : "—")}
        ${ln(ICON.shield, `Stop actuellement actif`, stopPx ? `${prixFmt(stopPx)} ${actif ? "· actif chez l'échange" : "· NON actif"}` : "—")}
        ${ln(ICON.shield, "Seuil dynamique de protection des gains", sg.seuil ? `${prixFmt(sg.seuil)}${sg.reglage === "simulation" ? "" : " · observation (stop non relevé)"}` : sg.disponible ? `pas encore activé (dès ${spct(sg.activation)} au sommet)` : "—")}
        ${ln(ICON.markets, "Prix maximal atteint depuis l'achat", sg.pic ? `${prixFmt(sg.pic)} · ${paris(sg.pic_ms)}` : "—")}
        ${ln(ICON.scale, "Bénéfice maximal atteint (net de frais)", sg.gain_max_net != null ? `<span class="${cls(sg.gain_max_net)}">${spct(sg.gain_max_net)}</span> (brut ${spct(sg.gain_max_brut)})` : "—")}
        ${ln(ICON.scale, "Bénéfice actuel (net de frais)", sg.gain_actuel_net != null ? `<span class="${cls(sg.gain_actuel_net)}">${spct(sg.gain_actuel_net)}</span>` : "—")}
        ${ln(ICON.shield, "Bénéfice théoriquement protégé", sg.gain_protege_net != null ? `<span class="${cls(sg.gain_protege_net)}">${spct(sg.gain_protege_net)}</span> · ${esc(sg.type_protection)}` : "—")}
        ${ln(ICON.alert, "Bénéfice abandonné depuis le sommet", sg.abandonne_depuis_sommet != null ? spct(-sg.abandonne_depuis_sommet) : "—")}
        ${ln(ICON.wallet, "Montant engagé (frais inclus)", eur(det.cout_eur))}${ln(ICON.layers, "Quantité", det.quantite ? Number(det.quantite).toLocaleString("fr-FR", { maximumFractionDigits: 8 }) : "—")}
        ${ln(ICON.scale, "Gain / perte latent", latEur !== null ? `<span class="${cls(latEur)}">${eur(latEur)} (${spct(lat)})</span>` : "—")}
        ${ln(ICON.coins, "Frais estimés (vente)", cur && qte ? "≈ " + eur(qte * cur * Number(d.frais_taux || 0)) : "—")}
        ${ln(ICON.markets, "Stratégie utilisée", `<span class="pill sim">${esc(nomStrategie((o && o.strategie) || (row && row.strategie)))}</span>`)}
        ${ln(ICON.info, "Ouverture de la position", o ? paris(o.ts) : "non enregistrée (position antérieure au patch 9)")}${ln(ICON.info, "Durée de détention", duree)}</div>`;
    } else if (t === "analyse") {
      const sortie = (o && o.sortie) || {};
      body = o ? `<div class="card raison"><h3>${ICON.robot} Raison de la position</h3>
          <p>Achat décidé par le moteur le ${paris(o.ts)} (stratégie ${esc(o.strategie)}, ordre ${esc(o.type_ordre || "")}, ${eur(o.montant_eur)}).</p>
          <ul class="why">${(o.raisons || []).map((x) => `<li>${esc(x)}</li>`).join("") || "<li>Signal de la stratégie confirmé ; aucune réserve enregistrée.</li>"}</ul></div>
        <div class="card dl"><h3>Indicateurs enregistrés à l'achat</h3>
          ${ln("", "Espérance nette par signal (après frais)", od.esperance_nette !== undefined ? spct(od.esperance_nette) : "—")}
          ${ln("", "Signaux passés indépendants", esc(od.n_signaux_independants ?? "—"))}${ln("", "Solidité statistique (t)", esc(od.t_statistique ?? "—"))}
          ${ln("", "Seuil t exigé à l'achat", od.seuil_t !== undefined ? esc(od.seuil_t) : "non enregistré")}
          ${od.perte_estimee_au_stop !== undefined ? ln("", "Perte estimée au stop (à l'achat, frais compris)", `${spct(-od.perte_estimee_au_stop)} · budget ${eur(od.budget_perte_eur)}`) : ""}
          ${od.contrainte_liante ? ln("", "Contrainte de taille", esc(od.contrainte_liante)) : ""}
          ${o.version_regles ? ln("", "Règles de décision", `${esc(o.version_regles)} · ${paris(o.instantane_ms || o.ts)}`) : ln("", "Règles de décision", "version non enregistrée (achat antérieur au patch 19)")}
          ${ln("", "Régime du marché", esc(od.regime ?? "—"))}${ln("", "Coût aller-retour estimé", od.cout_aller_retour !== undefined ? pct(od.cout_aller_retour) : "—")}
          ${ln("", "Niveau de risque (expérimental)", o.risque !== null && o.risque !== undefined ? `${Math.round(o.risque)}/100` : "—")}
          ${ln("", "Confiance (expérimentale)", o.confiance !== null && o.confiance !== undefined ? `${Math.round(o.confiance)}/100` : "—")}
          ${od.taille_reduite ? ln("", "Taille réduite (incertitude)", `${Math.round(od.taille_reduite * 100)} %`) : ""}${ln("", "Gestion du risque", esc(od.profil === "automatique" ? "automatique" : (od.profil ?? "—")))}</div>
        <div class="card"><h3>Conditions de vente</h3><ul class="why"><li>Stop : cours ≤ ${stopPx ? prixFmt(stopPx) : "—"} (${actif ? "ordre actif chez l'échange" : "surveillé par le moteur, ordre NON actif"}).</li>
          <li>Invalidation de la thèse : signal de sortie de la stratégie ${esc(o.strategie)} (après 3 bougies 1 h minimum).</li>
          <li>Durée maximale : ${sortie.max_bougies_1h ? `${esc(sortie.max_bougies_1h)} h` : "selon la stratégie"}.</li><li>Pas de Take Profit fixe.</li>
          <li>Sécurisation des gains (PATCH 30) : dès ${spct(sg.activation ?? 0.02)} au sommet, le stop suit le plus haut (paliers, distance adaptée à la volatilité, frais couverts) et n'est jamais abaissé.</li></ul></div>`
        : `<div class="card"><p class="mute">Décision d'achat non enregistrée pour cette position (ouverte avant le patch 9) : aucune explication n'est reconstituée.</p></div>`;
      body += mcCarte(m, (o && o.strategie) || (row && row.strategie) || "defaut");
      body += `<div class="card"><h3>Changements de protection</h3>${(d.stops || []).length ? d.stops.slice().reverse().map((x) => `<div class="row"><span class="mute">${paris(x.ts)}</span><span>${esc(x.type)} ${x.declencheur ? prixFmt(x.declencheur) : ""} · ${esc(x.statut)}</span></div>`).join("") : `<p class="mute">Aucun ordre de protection enregistré${actif ? "" : " : " + esc((row && row.raison) || "")}.</p>`}</div>`;
    } else {
      body = `<div class="card"><h3>Exécutions</h3>${(d.executions || []).slice().reverse().map((x) => `<div class="row"><span>${x.side === "buy" ? "Achat" : x.nature === "vente_complete" ? "Vente complète" : x.nature === "vente_partielle" ? "Vente partielle" : "Vente"} · ${paris(x.ts)}</span><span>${esc(x.amount)} × ${prixFmt(x.price)} · frais ${eur(x.fee_eur)}</span></div>`).join("") || `<p class="mute">Aucune exécution.</p>`}</div>
        <div class="card"><h3>Positions clôturées sur ${esc(m)}</h3>${(d.cloturees || []).map((x) => `<div class="row"><span>${paris(x.ouverture_ms)} → ${paris(x.cloture_ms)}</span><b class="${cls(x.resultat_eur)}">${eur(x.resultat_eur)}${x.rendement !== null ? ` (${spct(x.rendement)})` : ""}</b></div>`).join("") || `<p class="mute">Aucune position clôturée sur ce marché.</p>`}</div>`;
    }
    ui.posNiveaux = [{ type: "entree", prix: avg, label: "Entrée" }, stopPx ? { type: "stop", prix: stopPx, label: seuilSg && seuilSg >= stopBase ? "Seuil sécurisé" : actif ? "Stop Loss" : "Stop visé (non actif)", actif } : null,
      objectif ? { type: "stat", prix: objectif, label: "Objectif stat." } : null,
      sg.pic && sg.active ? { type: "stat", prix: sg.pic, label: "Sommet" } : null, cur ? { type: "prix", prix: Number(cur), label: "" } : null].filter(Boolean);
    const scard = (k, titre, v, sous, note) => `<div class="scen ${k}"><span>${titre}</span>${v}${sous ? `<small>${sous}</small>` : ""}${note ? `<em>${note}</em>` : ""}</div>`;
    return `<div class="pos-top"><button class="icon-btn" id="pos-back" aria-label="Retour">${ICON.back}</button><h1>Détail de la position</h1><span></span></div>
      <div class="pos-hero">${coin(m)}<div><b>${esc(m)}</b><span class="mute">${ICON.markets} ${esc(nomStrategie((o && o.strategie) || (row && row.strategie)))} · ${actif ? (sg.type_protection === "sécurisation des gains" ? `<span class="good">${ICON.shield} Gains sécurisés (${spct(sg.gain_protege_net)} au déclenchement)</span>` : `<span class="good">${ICON.shield} Protégée contre les pertes</span> <span class="mute">· gains pas encore sécurisés</span>`) : `<span class="bad">${ICON.alert} NON protégée</span>`}</span></div></div>
      <div class="pos-price"><b id="pos-prix">${prixFmt(cur)}</b>${lat !== null ? `<span class="pill ${lat >= 0 ? "ok" : "inc"}">${spct(lat)}</span>` : ""}</div>
      ${!actif && row ? `<p class="reason bad">⚠ NON PROTÉGÉE : ${esc(row.raison || "raison non publiée")}</p>` : ""}
      <div class="ptabs">${tabs.map(([k, l]) => `<button type="button" class="${k === t ? "on" : ""}" data-ptab="${k}">${l}</button>`).join("")}</div>
      ${body}
      ${sc ? `<div class="scens">${scard("sc-fav", "Objectif statistique indicatif", sc.fav ? `<b class="${sc.fav.pct >= 0 ? "good" : "bad"}">${spct(sc.fav.pct)}</b>` : "<b>—</b>", sc.fav ? `(${sc.fav.eur >= 0 ? "+" : ""}${eur(sc.fav.eur)})` : "", sc.fav ? "75e centile des cycles passés, à l'achat ; pas un ordre" : "aucun objectif fixe")}
        ${scard(sc.def && sc.def.pct >= 0 ? "sc-fav" : "sc-def", sc.def && sc.def.pct >= 0 ? "Gain net au seuil de sécurisation" : "Perte estimée au stop", sc.def ? `<b class="${sc.def.pct >= 0 ? "good" : "bad"}">${spct(sc.def.pct)}</b>` : "<b>—</b>", sc.def ? `(${sc.def.eur > 0 ? "+" : ""}${eur(sc.def.eur)})` : "", sc.def ? (sc.def.actif ? "stop actuel, actif ; non garanti (glissement)" : "stop actuel, NON actif ; non garanti") : "stop inconnu")}
        ${scard("sc-rat", "Rapport objectif / perte", `<b>${sc.ratio ? "1 : " + sc.ratio.toFixed(2).replace(".", ",") : "—"}</b>`, "", "indicatif ; frais de vente inclus")}</div>
        <p class="reason">Position entière (${esc(qte ? Number(qte).toLocaleString("fr-FR", { maximumFractionDigits: 8 }) : "—")} unités, coût frais d'achat inclus), comparée à l'objectif enregistré à l'achat et au stop ACTUEL. Ce rapport n'est pas le critère d'achat : l'achat exige une espérance nette positive et démontrée sur TOUS les cycles passés (espérance et t enregistrés dans l'onglet Analyse).</p>` : ""}`;
  },
  async accueil() {
    // PATCH 14 (accueil) : /api/portefeuilles fournit AUSSI le portefeuille principal complet (aucune requête en double)
    // /api/portfolio (positions, protections, alertes, bénéfice) + /api/portefeuilles (vue des trois portefeuilles) :
    // autant de requêtes qu'avant (la courbe du principal est incluse dans /api/portefeuilles), aucune en double
    const [st, pf, rp, mk, inc, bq] = await Promise.all([api("/api/status"), api("/api/portfolio"),
      // PATCH 17 (P0) : une vue secondaire en échec n'empêche plus l'affichage de l'accueil (valeurs du portefeuille
      // principal reprises de /api/portfolio ; courbe absente, signalée)
      avecDelai(api(`/api/portefeuilles?periode=${encodeURIComponent(periodePf())}`), 3000, { portefeuilles: [], indisponible: true }),
      api("/api/markets").catch(() => ({})), api("/api/incidents").catch(() => ({})),
      avecDelai(api("/api/bilans"), 1500, null), noms()]);   // PATCH 30 : carte du bilan (jamais bloquante)
    lastStatus = st; banner(st); ui.mkCache = mk;
    ui.held = positionRows(pf).map((r) => r.marche);
    const reel = modeInfo(st).kind === "real";
    const nAl = alertsFrom(st, pf).length;
    const pp = (rp.portefeuilles || []).find((x) => x.cle === "principal") || {};
    return `${pageHead(`<span class="logo">${LOGO}</span>`, "Nelyqor", "Tableau de bord", `${statePill(st.etat)}<a class="icon-btn" href="#alerts" aria-label="Alertes">${ICON.bell}${nAl ? `<span class="dot"></span>` : ""}</a>`)}
    ${alertsCard(st, pf, inc)}
    ${portefeuillePrincipal(pp, pf, reel)}
    ${carteBilan(bq)}
    ${rp.indisponible ? `<p class="reason" id="pf-indispo">Courbe du portefeuille momentanément indisponible : nouvel essai à la prochaine actualisation.</p>` : ""}
    <div class="card pf-moteur"><div class="row"><span>${ICON.robot} <b>Moteur de trading</b></span><b class="${st.moteur_vivant !== false && !st.moteur_perime ? "good" : "bad"}">${st.moteur_vivant !== false && !st.moteur_perime ? "En ligne" : "Hors ligne"}</b></div>
      <p class="mute">Un seul portefeuille · ${reel ? "argent réel" : "trading réel désactivé"} · stratégies validées coopérant sur le même capital (aucun double comptage)</p></div>
    ${positionsCard(pf, mk)}
    <div class="card" id="historique-inv"><div class="card-t">${ICON.swap}<span class="grow">Historique des investissements</span></div>
      <div class="inv" data-inv="principal"><p class="mute">Chargement…</p></div></div>
    ${riskCard(mk, pf)}
    ${robotCard(st)}
    <button class="btn danger" id="btn-stop">${ICON.stop} Arrêt d'urgence (bloque les entrées)</button>
    <p class="mute">Aucun rendement n'est garanti. Une simulation n'est pas une transaction réelle.</p>`;
  },
  async portefeuilles() {
    const [r] = await Promise.all([api(`/api/portefeuilles?periode=${encodeURIComponent(periodePf())}`), noms()]);
    ui.pfMode = r.mode;
    return `<div class="pos-top"><button class="icon-btn" data-goto="accueil" aria-label="Retour">${ICON.back}</button><h1>Mon portefeuille</h1><span></span></div>
    <p class="reason">${esc(r.note || "")}</p>
    ${periodesPf()}
    ${(r.portefeuilles || []).filter((x) => x.cle === "principal").map(detailPf).join("")}
    <p class="reason">Les portefeuilles expérimentaux et les archives des portefeuilles adaptatifs sont consultables dans l'onglet <b>IA</b> ; ils ne sont jamais additionnés à ce portefeuille.</p>
    <p class="mute">${esc(r.source || "")}</p>`;
  },
  async marches() {
    const [m] = await Promise.all([api("/api/markets"), noms()]);
    ui.mData = m;
    const f = ui.mFiltre;
    const fb = (k, t) => `<button data-mfiltre="${k}" class="${f === k ? "on" : ""}">${t}</button>`;
    return `${pageHead(icoBox(ICON.markets), "Marchés", `Scan : ${m.maj || "—"}`, "")}
    <div class="search">${ICON.search}<input id="mk-q" type="search" placeholder="Rechercher (BTC, Solana…)" value="${esc(ui.mQ === "" ? "" : ui.mQ)}" autocomplete="off" enterkeyhint="search" aria-label="Rechercher une crypto"></div>
    <div class="filters" role="tablist">${fb("tous", "Tous")}${fb("eligibles", "Éligibles")}${fb("majors", "Majors")}${fb("altcoins", "Altcoins")}${fb("favoris", "★ Favoris")}</div>
    <p class="reason">« Majors » : les ${MAJORS_N} marchés au plus fort volume sur 24 h. ${esc(m.note || "")} Prix et variation 24 h : Bitvavo ; mini-graphique : 48 dernières heures (si chargées).</p>
    <div id="mk-list">${marketList()}</div>`;
  },
  // PATCH 18 — page graphique d'un marché : COURBE (11 périodes, temps réel), supports / résistances en option
  async graphique() {
    const m = ui.gMk, u = ui.gPer || "24h";
    if (!m) return views.marches();
    if (!ui.gData || ui.gData.marche !== m || ui.gData.periode !== u) ui.gData = await courbeDe(m, u);
    if (!ui.gData.disponible) attendreGraphique(m, u);
    const d = ui.gData;
    // niveaux techniques (bougies 4 h du magasin) chargés en arrière-plan : n'empêchent jamais l'affichage
    if (!ui.gSR || ui.gSR.marche !== m) {
      ui.gSR = { marche: m };
      api(`/api/graphique/${encodeURIComponent(m)}?unite=4h&n=500`).then((r) => {
        if (!r.disponible || ui.gMk !== m) return;
        const cl = (r.bougies || []).map((b) => Number(b[4]));
        ui.gSR = { marche: m, niveaux: r.niveaux || {}, rsi: cl.length ? rsiDernier(cl) : null };
        if (tab === "graphique" && ui.gMk === m && !$("#g-sr-card")) { dernierHtml = ""; render(); }
      }).catch(() => {});
    }
    const n = (ui.gSR && ui.gSR.niveaux) || null;
    return `<div id="g-page"><div class="pos-top"><button class="icon-btn" data-goto="marches" aria-label="Retour">${ICON.back}</button><h1 class="cr-titre">${coin(m, true)}<span>${esc((NOMS && NOMS[baseOf(m)]) || baseOf(m))}</span></h1><span></span></div>
      <p class="mute cr-sous">${esc(m)} · prix en euros · Bitvavo</p>
      ${htmlCourbe("g", d, u)}
      ${n ? `<div class="card dl" id="g-sr-card"><div class="card-t"><span class="grow"><b>Supports et résistances</b></span>
          <button type="button" class="chip-btn ${ui.gSRon ? "on" : ""}" id="g-sr" aria-pressed="${!!ui.gSRon}">${ui.gSRon ? "Masquer" : "Afficher"} sur la courbe</button></div>
        ${(n.resistances || []).slice().reverse().map((x) => `<div class="drow"><span class="pill inc">Résistance</span><span>${esc(x.touches)} contacts</span><b>${prixFmt(x.prix)}</b></div>`).join("")}
        ${(n.supports || []).map((x) => `<div class="drow"><span class="pill ok">Support</span><span>${esc(x.touches)} contacts</span><b>${prixFmt(x.prix)}</b></div>`).join("")}
        <p class="mute">${esc(n.methode || "")}${ui.gSR.rsi !== null && ui.gSR.rsi !== undefined ? ` · RSI 14 (bougies 4 h) : ${ui.gSR.rsi.toFixed(0)}` : ""}</p></div>` : ""}
      ${mcCarte(m, "defaut")}
      <div class="card"><p class="mute">Source : ${esc((d && d.source) || "Bitvavo")}. Courbe verte si le prix est au-dessus de son niveau au début de la période (ligne pointillée), rouge en dessous. Aucun point inventé : un trou dans les données reste un trou.</p></div></div>`;
  },
  async actus() {
    const [n] = await Promise.all([api("/api/actualites").catch(() => ({ disponible: false, actualites: [] })), noms()]);
    ui.nData = n;
    const f = ui.nFiltre;
    const fb = (k, t) => `<button data-nfiltre="${k}" class="${f === k ? "on" : ""}">${t}</button>`;
    return `${pageHead(icoBox(ICON.robot), "Actualités", "Actualités détectées et filtrées par le robot", q("actus"))}
    <div class="filters">${fb("toutes", "Toutes")}${fb("importantes", "Importantes")}${fb("risques", "Baissières")}${fb("haussieres", "Haussières")}${fb("mescryptos", "Mes cryptos")}</div>
    <p class="reason">${esc(n.note || "")}${n.genere_ms ? ` Mise à jour : ${esc(relTime(n.genere_ms))}.` : ""}${n.traduction && !n.traduction.disponible ? " Traduction momentanément indisponible : certains textes restent en langue originale (VO)." : ""} Touchez une actualité pour l'analyse complète.</p>
    <div id="news-list">${newsList()}</div>
    ${n.regles && Object.keys(n.regles).length ? `<button class="btn ghost" id="btn-news-rules">${ICON.info} Comment l'impact et l'importance sont-ils établis ?</button>` : ""}`;
  },
  async strategies() {
    const [r, l, pf, mk, sr] = await Promise.all([api("/api/robot"), api("/api/laboratoire").catch(() => ({})), api("/api/portfolio").catch(() => ({})),
      api("/api/markets").catch(() => ({ rows: [] })), api("/api/robot/refus").catch(() => ({})), noms()]);
    ui.robot = r; ui.mData = mk;
    const [activiteStrat, appr, manq, xp, xpl, jd] = await Promise.all([api("/api/strategies/activite").catch(() => null),
      api("/api/strategies/apprentissage").catch(() => null), api("/api/opportunites_manquees").catch(() => null),
      api("/api/experimental").catch(() => null), api("/api/exploration").catch(() => null),
      api("/api/journal_decisions").catch(() => null)]);
    const e = r.explication || null;
    const prof = r.profil || {};
    const ra = prof.description || {};
    const h = (e && e.horaires) || {};
    const lect = (x) => String(x || "").normalize("NFD").replace(/[̀-ͯ]/g, "");
    const pil = ((ui.mData && ui.mData.rows) || []);
    const pilOf = (m) => (pil.find((x) => x.market === m) || {}).piliers;
    const coins = e ? (e.analyses || []).map((m) => { const p = pilOf(m); return `<button type="button" class="chip" data-pil="${esc(m)}">${coin(m, true)}${esc(baseOf(m))}${p ? ` <span class="dot-l ${lect(p.synthese)}" title="${esc(p.synthese)}"></span>` : ""}</button>`; }).join("") : "";
    const opps = e ? (e.opportunites || []) : [];
    const motifs = e ? (e.refus_par_motif || []) : [];
    const maxM = Math.max(1, ...motifs.map((m) => m.n));
    const rk = (e && e.risque) || {};
    const lab = l.laboratoire || null;
    const ret = l.retour_experience || null;
    const vf = (lab && lab.verdicts_filtres) || [];
    const fa = new Set(l.filtres_actifs || r.filtres_actifs || []);
    const lib = Object.fromEntries((l.filtres || []).map((f) => [f.nom, f.libelle]));
    const act = lab && lab.actualites;
    return `${pageHead(icoBox(ICON.sliders), "Stratégies", "Risque automatique, raisonnement du robot et apprentissage", "")}
    <div class="card hero" id="risque-auto"><div class="card-t">${ICON.sliders}<span class="grow">Gestion automatique du risque</span>${q("profil")}</div>
      <p class="reason">${esc(ra.resume || "Le robot détermine lui-même le risque, la taille et la protection de chaque opportunité.")}</p>
      ${e && e.seuil_statistique ? `<div class="row sub" id="seuil-effectif"><span>Seuil t réellement appliqué</span><b>${esc(e.seuil_statistique.effectif)}</b></div>
      <p class="mute">Seuil corrigé des tests multiples (${esc(e.seuil_statistique.seuil_corrige)} pour ${esc(e.seuil_statistique.strategies)} stratégies × ${esc(e.seuil_statistique.marches_surveilles)} marchés), jamais sous ${esc(e.seuil_statistique.k_profil)}. La gestion automatique règle la taille, jamais l'exigence statistique.</p>` : ""}
      <div class="row sub"><span>Réserve d'euros minimale</span><span>${pct(0.1)}</span></div>
      <div class="row sub"><span>Exposition totale maximale</span><span>${pct(0.9)}</span></div>
      <details><summary class="mute">Comment le robot décide</summary><ul class="why">${(ra.regles || []).map((x) => `<li>${esc(x)}</li>`).join("")}</ul></details></div>
    ${stratCartes(activiteStrat)}
    ${manqueesCarte(manq)}
    ${apprentissageCarte(appr)}

    <div class="card" id="raisonnement"><div class="card-t">${ICON.robot}<span class="grow">Ce que fait le robot</span>${q("raisonnement")}</div>
      ${e ? `<div class="row"><span>État</span>${statePill(e.etat)}</div>
      <div class="row"><span>Dernière analyse</span><span>${esc(relTime(h.derniere_analyse_ms))}</span></div>
      <div class="row"><span>Prochaine analyse</span>${prochaineAnalyse(h)}</div>
      ${h.cadence_mesuree && h.cadence_mesuree.n ? `<div class="row sub"><span>Cadence réelle (${esc(h.cadence_mesuree.n)} derniers cycles)</span><span>${Math.round(h.cadence_mesuree.intervalle_median_ms / 1000)} s en médiane · max ${Math.round(h.cadence_mesuree.intervalle_max_ms / 1000)} s${h.cadence_mesuree.cycles_en_retard ? ` · <b class="bad">${esc(h.cadence_mesuree.cycles_en_retard)} en retard (&gt; 2 min)</b>` : ""}</span></div>` : ""}
      <div class="row"><span>${esc(h.prochaine_bougie_libelle || "Prochaine bougie horaire")}</span><span>${h.prochaine_bougie_ms ? new Date(h.prochaine_bougie_ms).toLocaleTimeString("fr-FR", { timeZone: "Europe/Paris", hour: "2-digit", minute: "2-digit" }) : "—"}</span></div>
      <p class="reason">${esc(h.prochaine_analyse_note || "")} ; ${esc(h.prochaine_bougie_note || "")}.</p>
      <h3>Pourquoi</h3><ul class="why" id="pourquoi">${(e.pourquoi || []).map((x) => `<li>${esc(x)}</li>`).join("")}</ul>` : `<p class="mute">Aucun cycle publié pour l'instant : le moteur n'a pas encore analysé les marchés.</p>`}</div>

    <div class="card" id="analysees"><div class="card-t">${ICON.search}<span class="grow">Cryptomonnaies analysées</span>${q("piliers")}</div>
      ${e ? `<p class="mute">${e.analyses.length} analysée(s) sur ${e.eligibles} éligible(s) et ${e.surveilles} surveillée(s). Touchez une crypto pour ses trois piliers.</p>
      <div class="coins-row">${coins || `<span class="mute">Aucune.</span>`}</div>
      ${(e.non_eligibles_par_cause || []).length ? `<details id="non-eligibles"><summary>Pourquoi ${esc(e.n_non_eligibles ?? (e.surveilles - e.eligibles))} crypto(s) sur ${esc(e.surveilles)} ne sont pas éligibles</summary>
        ${e.non_eligibles_par_cause.map((x) => `<div class="row"><span>${esc(x.libelle)}</span><b>${esc(x.n)}</b></div>`).join("")}
        <p class="mute">Cause principale de chaque crypto (une crypto peut en cumuler plusieurs). Les éligibles sans signal d'achat d'une stratégie ne sont pas « analysées » en détail.</p></details>`
        : (e.non_eligibles || []).length ? `<p class="reason">Non éligibles : ${e.non_eligibles.map((x) => `${esc(x.raison)} (${x.n})`).join(" · ")}</p>` : ""}` : `<p class="mute">—</p>`}</div>

    <div class="card" id="opportunites"><div class="card-t">${ICON.target}<span class="grow">Opportunités détectées</span><span class="pill neutral">${opps.length}</span></div>
      ${opps.length ? opps.slice(0, 12).map((o) => `<div class="opp">${coin(o.marche, true)}<div class="grow"><div class="row" style="padding:0"><b>${esc(baseOf(o.marche))} · ${esc(o.strategie)}</b><span class="pill ${o.statut === "achetée" ? "ok" : "pause"}">${esc(o.statut)}</span></div>
        <p class="reason">${esc(o.motif_libelle)}${o.risque !== null && o.risque !== undefined ? ` · risque ${Number(o.risque).toFixed(0)}/100` : ""}${o.avantage_prudent !== null && o.avantage_prudent !== undefined ? ` · gain prudent ${spct(o.avantage_prudent)}` : ""}</p></div></div>`).join("") : `<p class="mute">Aucun signal d'achat au dernier cycle. Rester inactif est un choix normal.</p>`}</div>

    <div class="card" id="refus"><div class="card-t">${ICON.shield}<span class="grow">Signaux refusés et motifs</span><span class="pill neutral">${e ? e.n_refuses : 0}</span></div>
      ${motifs.length ? motifs.map((m) => `<div class="row" style="border:0;padding-bottom:0"><span>${esc(m.libelle)}</span><b>${m.n}</b></div><div class="bar"><i style="width:${(100 * m.n / maxM).toFixed(0)}%"></i></div>`).join("") : `<p class="mute">Aucun signal refusé au dernier cycle.</p>`}
      ${opps.filter((o) => o.statut !== "achetée").slice(0, 3).map((o) => `<p class="reason"><b>${esc(baseOf(o.marche))}</b> : ${esc((o.raisons || []).slice(-1)[0] || "")}</p>`).join("")}</div>

    <div class="card" id="suivi-refus"><div class="card-t">${ICON.info}<span class="grow">Suivi expérimental des refus</span><span class="pill neutral">observation</span></div>
      ${sr && sr.disponible ? (() => {
        const rs = sr.resume || {};
        const hz = rs.horizons_min || [5, 15, 30, 60, 240];
        const pm = rs.par_motif || [];
        return `<p class="reason">${esc(rs.n_termines_cumul || 0)} signaux refusés jugés à 240 min, ${esc(rs.n_en_cours || 0)} en cours de suivi.</p>
        ${pm.length ? pm.map((m) => `<div class="row" style="border:0;padding-bottom:0"><span>${esc(m.libelle)}</span><b>${m.n}</b></div>
          <div class="row sub"><span>Bons refus / mauvais refus / non évaluables (jugés à ${esc(rs.horizon_jugement_min || 240)} min)</span><span>${m.bons_refus ?? 0} / ${m.mauvais_refus ?? 0} / ${m.non_evaluables ?? 0}${m.part_mauvais_refus !== null && m.part_mauvais_refus !== undefined ? ` (${pct(m.part_mauvais_refus)})` : ""}</span></div>
          <div class="row sub"><span>Résultat hypothétique moyen après frais</span><span>${hz.map((h) => `${h} min ${spct((m.net_moyen_par_horizon || {})[String(h)])}`).join(" · ")}</span></div>`).join("") : `<p class="mute">Aucun signal refusé n'a encore atteint 240 minutes de suivi.</p>`}
        ${(() => { const cm = ((rs.contrefactuel || {}).par_motif || []); if (!cm.length) return ""; return `<h3>Si ces signaux avaient été achetés (stop 2,5 ATR, frais, écart, glissement)</h3>${cm.map((c) => { const x = (c.sorties || {}).horizon_240 || {}; const t = (c.sorties || {}).suiveur_240 || {}; return `<div class="row" style="border:0;padding-bottom:0"><span>${esc(c.libelle)}</span><b>${x.n ? `${esc(x.gagnants)}/${esc(x.n)} gagnants · ${spct(x.net_moyen)}` : `${esc(c.evalues)}/${esc(c.n)} évalués`}</b></div>
          <div class="row sub"><span>240 min · stop suiveur · stops touchés</span><span>${x.n ? `${spct(x.net_moyen)} · ${t.n ? spct(t.net_moyen) : "—"} · ${esc(x.stops_touches)}` : "—"}</span></div><p class="mute">${esc(c.conclusion)}</p>`; }).join("")}`; })()}
        <details><summary class="mute">Derniers signaux refusés suivis</summary>${(sr.signaux || []).slice(0, 15).map((x) => `<p class="reason"><b>${esc(baseOf(x.marche))} · ${esc(x.strategie)}</b> ${esc(new Date(x.ts).toLocaleString("fr-FR"))} à ${esc(x.prix_achat)} € — ${esc(x.raison)}<br>${hz.map((h) => { const v = (x.horizons || {})[String(h)]; return `${h} min ${v ? spct(v.net) : "…"}`; }).join(" · ")} — <i>${esc(x.statut)}</i></p>`).join("")}</details>
        <p class="mute">${esc(rs.methode || "")}. ${esc(rs.avertissement || "")}</p>`;
      })() : `<p class="mute">${esc((sr && sr.raison) || "Suivi en attente du prochain cycle.")}</p>`}</div>

    ${(() => {
      // PATCH 27 : mode expérimental (simulation seulement) et registre par stratégie expérimentale
      if (!xp) return "";
      const x = xp.strategies_patch27 || {};
      const rg = x.regles || {};
      const reg = x.registre || {};
      const refs = x.references_laboratoire_eur || {};
      const actifProp = xp.actif && (xp.reglage || {}).autorisation === "proprietaire";
      const ligne = (nom) => { const m = reg[nom] || {}; return `<div class="row" style="border:0;padding-bottom:0"><span><b>${esc(nom)}</b> · <i>${esc(m.statut || "expérimental (non validé)")}</i></span><span>${esc(m.achats ?? 0)} achats</span></div>
        <div class="row sub"><span>Ventes · gagnantes / perdantes · réussite</span><span>${esc(m.ventes ?? 0)} · ${esc(m.gagnantes ?? 0)} / ${esc(m.perdantes ?? 0)} · ${m.taux_reussite !== null && m.taux_reussite !== undefined ? pct(m.taux_reussite) : "—"}</span></div>
        <div class="row sub"><span>Net après frais · frais · perte max cumulée</span><span>${esc(m.resultat_net_eur ?? 0)} € · ${esc(m.frais_eur ?? 0)} € · ${esc(m.perte_max_cumulee_eur ?? 0)} €</span></div>
        <div class="row sub"><span>Référence laboratoire (déficit)</span><span class="bad">${esc(m.reference_laboratoire_eur ?? refs[nom] ?? "—")} €</span></div>
        <p class="mute">${esc(m.conclusion || "")}</p>`; };
      return `<div class="card" id="experimental-p27"><div class="card-t">${ICON.flask}<span class="grow">Mode expérimental (simulation)</span><b class="${xp.actif ? "warn" : "mute"}">${xp.actif ? (actifProp ? "actif · autorisé par vous" : "actif") : "désactivé"}</b></div>
        <p class="reason">Stratégies ${esc((x.strategies || []).join(", "))} : achats FICTIFS sans rentabilité démontrée (déficitaires au laboratoire). Exposition expérimentale ≤ ${pct(Number(rg.budget_fraction || 0.1))} du portefeuille, ${esc(rg.positions_max ?? 3)} positions au plus, risque ${pct(rg.risque_par_position || 0.005)} du capital par position (${pct(rg.risque_position_correlee || 0.0025)} si corrélée), stop posé à chaque achat. La garde du moteur principal est inchangée. Trading réel : désactivé.</p>
        ${(x.strategies || []).map(ligne).join("")}
        <p class="mute">Références du laboratoire (pertes) : ${Object.entries(refs).map(([k, v]) => `${esc(k)} ${esc(v)} €`).join(" · ")}. V1 à V4 : définitions non retrouvées, non intégrées.</p>
        ${xp.actif ? `<button class="btn ghost" id="btn-exp-off">Désactiver le mode expérimental</button>` : `<button class="btn" id="btn-exp-on">Autoriser le mode expérimental (simulation)</button>`}</div>`;
    })()}
    ${explorationCarte(xpl)}
    ${journalDecisionsCarte(jd)}

    <div class="card" id="risque-estime"><div class="card-t">${ICON.alert}<span class="grow">Niveau de risque estimé</span></div>
      <div class="row"><span>Exposition du portefeuille</span><b>${pct(rk.exposition_part)} · ${esc(rk.exposition_niveau || "—")}</b></div>
      <div class="row"><span>Positions ouvertes</span><span>${esc(rk.positions ?? "—")}</span></div>
      <div class="row"><span>Risque moyen des signaux</span><span>${rk.risque_signaux_moyen !== null && rk.risque_signaux_moyen !== undefined ? `${esc(rk.risque_signaux_moyen)}/100 · ${esc(rk.risque_signaux_niveau)}` : "—"}</span></div>
      <p class="reason">${esc(rk.note || "Score expérimental, non calibré.")}</p></div>

    <div class="card" id="apprentissage"><div class="card-t">${ICON.flask}<span class="grow">Apprentissage : réussites, aléas, erreurs</span>${q("retour")}</div>
      ${ret && ret.n ? `<div class="row"><span>Transactions analysées</span><b>${ret.n}</b></div>
        ${Object.entries(ret.par_categorie || {}).filter(([, n]) => n).map(([k, n]) => `<div class="row sub"><span>${esc((ret.libelles || {})[k] || k)}</span><b>${n}</b></div>`).join("")}
        <ul class="why">${(ret.lecons || []).slice(0, 6).map((x) => `<li>${esc(x)}</li>`).join("")}</ul>
        ${ret.reevaluation && (ret.reevaluation.par_strategie || []).length ? `<details id="reevaluation"><summary class="mute">Réévaluation statistique par stratégie</summary>
          ${ret.reevaluation.par_strategie.map((x) => `<div class="row" style="border:0;padding-bottom:0"><span><b>${esc(nomStrategie(x.strategie))}</b> · ${x.n} transactions</span><span class="pill ${x.reevaluation_recommandee ? "pause" : "neutral"}">${esc(x.statut)}</span></div>
            <div class="row sub"><span>Gains / pertes</span><span>${pct(x.frequence_gains)} de gains · gain moyen ${spct(x.gain_moyen)} · perte moyenne ${spct(x.perte_moyenne)}</span></div>
            <div class="row sub"><span>Espérance nette réalisée</span><span>${spct(x.esperance_realisee)}${x.t !== null && x.t !== undefined ? ` (t = ${esc(x.t)})` : ""} · annoncée ${spct(x.esperance_annoncee_moyenne)}</span></div>
            <div class="row sub"><span>Résultat net · frais moyens</span><span>${eur(x.resultat_net_eur)} · ${pct(x.frais_part_moyenne)} par transaction</span></div>
            <div class="row sub"><span>Plus longue série de pertes</span><span>${esc(x.plus_longue_serie_pertes)}${x.proba_serie_si_independantes !== null && x.proba_serie_si_independantes !== undefined ? ` (probabilité ${pct(x.proba_serie_si_independantes)})` : ""}</span></div>
            ${(x.motifs || []).map((m) => `<p class="reason warn">${esc(m)}</p>`).join("")}`).join("")}
          <p class="mute">${esc(ret.reevaluation.note || "")}</p></details>` : ""}` : `<p class="mute">${esc(((ret && ret.lecons) || ["Aucune transaction terminée : rien à analyser pour l'instant."])[0])}</p>`}
      <p class="reason">Aucune stratégie active n'est modifiée automatiquement.</p></div>

    <div class="card" id="laboratoire"><div class="card-t">${ICON.cube}<span class="grow">Laboratoire isolé</span>${q("labo2")}</div>
      ${lab && lab.disponible ? `<p class="mute">${esc(lab.source)} · ${lab.marches.length} marché(s) · période inédite de ${esc(lab.periode.jours)} jours · ${esc(relTime(lab.genere_ms))}</p>
        ${vf.map((v) => `<div class="row"><span>${esc(lib[v.filtre] || v.filtre)}<br><span class="mute">${esc(v.raison)}</span></span>
          ${v.valide ? `<button class="btn ${fa.has(v.filtre) ? "" : "primary"}" style="width:auto;margin:0" data-filtre="${esc(v.filtre)}" data-on="${fa.has(v.filtre) ? 1 : 0}">${fa.has(v.filtre) ? "Retirer" : "Activer"}</button>` : `<span class="pill pause">non validé</span>`}</div>`).join("")}
        ${act ? `<div class="row"><span>${esc(lib.actualites || "Actualités")}<br><span class="mute">${esc(act.raison)} · filtre de risque, jamais une raison d'acheter</span></span><span class="pill ${act.valide ? "ok" : "pause"}">${act.valide ? "efficace" : "non validé"}</span></div>` : ""}
        <p class="reason">Critère fixé à l'avance : amélioration significative (IC 95 %), baisse maximale non aggravée, résultat net positif après frais, au moins 30 transactions et 90 jours.</p>`
        : `<p class="mute">${lab ? esc(lab.raison || "Rapport indisponible.") : "Le laboratoire n'a pas encore publié de rapport (premier passage dans les 24 h suivant l'installation)."}</p>`}
      ${[...fa].length ? `<p class="reason">Filtres actifs (simulation) : ${[...fa].map((f) => esc(lib[f] || f)).join(", ")}</p>` : `<p class="reason">Aucun filtre actif : les décisions suivent les stratégies d'origine.</p>`}</div>

    <div class="card capital sim" id="capital-fictif"><div class="card-t">${ICON.coins}<span class="grow">Capital de simulation</span>${q("apport")}</div>
      <div class="row"><span>Capital fictif actuel</span><b>${eur(pf.equity_eur)}</b></div>
      <div class="row"><span>Capital de départ</span><span>${eur(pf.capital_initial_eur)}</span></div>
      ${pf.nouveau_depart ? `<div class="row" id="nouveau-depart"><span>Nouveau départ</span><span>${esc(new Date(pf.nouveau_depart.ts_ms).toLocaleDateString("fr-FR"))} · version ${esc(String(pf.nouveau_depart.version_moteur || "?").slice(0, 7))}</span></div>` : ""}
      <div class="row"><span>Apports fictifs</span><span id="apports">${eur(pf.apports_nets_eur)}</span></div>
      <div class="row"><span>Bénéfice de trading (hors apports)</span><b class="${cls(pf.pnl_trading_eur)}">${eur(pf.pnl_trading_eur)}</b></div>
      ${pf.mode === "real" ? `<p class="reason bad">Mode réel actif : l'apport fictif ne concerne que la simulation.</p>` : ""}
      <div class="cap-add"><input id="apport-montant" inputmode="decimal" placeholder="Montant en euros fictifs" aria-label="Montant à ajouter" autocomplete="off">
        <button class="btn primary" id="btn-apport">${ICON.plus} Ajouter</button></div>
      <p class="reason">Rien n'est effacé : historique, pertes et performances restent. L'apport n'est pas compté comme un gain.</p></div>
    <p class="mute">Aucun rendement n'est garanti. Les réglages et filtres ne sont pas des promesses de gain.</p>`;
  },
  async ia() {
    const [s, rq, es, rp] = await Promise.all([api("/api/strategies"), api("/api/ia/recherche").catch(() => null),
      api("/api/essai").catch(() => null), api("/api/portefeuilles?periode=max").catch(() => null), noms()]);
    const rep = s.rapport_lab;
    return `${pageHead(icoBox(ICON.ia), "IA", "Stratégies, modèles et laboratoire", "")}
    ${rq ? iaRecherche(rq) : ""}
    ${es ? iaExperimentaux(es) : ""}
    ${rp ? iaArchives(rp) : ""}
    <button type="button" class="card radar-lien" data-goto="radar"><div class="card-t">${ICON.target}<span class="grow">Trading adaptatif et Radar</span>${ICON.chevron}</div>
      <p class="mute">Pourquoi le robot achète, conserve, vend, attend ou rachète ; tendance détectée ; rentabilité nette estimée. En second plan : nouvelles cotations et analyse à la seconde.</p></button>
    ${labCard(s.suivi_prospectif)}
    <div class="card"><div class="card-t">${ICON.layers}<span class="grow">Registre des stratégies</span></div>
      ${s.registre.map((r) => `<div class="row"><span><b>${esc(r.name)}</b><br><span class="mute">${esc(r.version)}</span></span><span class="pill ${r.status === "actif" ? "real" : "sim"}">${esc(r.status)}</span></div>`).join("") || `<p class="mute">Registre vide.</p>`}</div>
    ${rep ? `<div class="card"><div class="card-t">${ICON.flask}<span class="grow">Dernier rapport du laboratoire</span></div><p class="mute">Données : ${esc(rep.source)} · ${esc(rep.date)}</p>
      ${rep.resultats.map((x) => `<div class="gen">${icoBox(ICON.cube)}<div class="grow"><div class="gen-t"><b>${esc(x.strategy)}</b>${x.promu ? `<span class="pill ok">promu</span>` : `<span class="pill pause">non validé</span>`}</div>
        <span class="mute">Hors échantillon : <b class="${cls(x.holdout_net)}">${pct(x.holdout_net)}</b> · PF ${Number(x.pf).toFixed(2)} · ${x.trades} trades</span>
        ${(x.non_satisfaits || []).length ? `<span class="reason">Critères non satisfaits : ${esc(x.non_satisfaits.join(" · "))}</span>` : ""}</div></div>`).join("")}
      <div class="row"><span>Achat passif BTC (même période)</span><span>${pct(rep.buy_hold_btc)}</span></div>
      <div class="row"><span>100 € conservés</span><span>0 %</span></div></div>` : `<div class="card"><p class="mute">Aucun rapport de laboratoire.</p></div>`}
    <h2>Expériences récentes</h2>${s.experiences.slice(0, 20).map((e) => `<div class="card"><div class="row"><span><b>${esc(e.strategy)}</b> · ${esc(e.kind)}</span><span class="mute">${paris(e.ts)}</span></div>
      <div class="row mute"><span>${esc(e.data_source)}</span><span class="${cls(e.metrics.net_return)}">${pct(e.metrics.net_return)} · ${e.metrics.n_trades} trades</span></div></div>`).join("") || `<p class="mute">Aucune expérience récente.</p>`}`;
  },
  async capital() {
    const [o, f, pf, , cb] = await Promise.all([api("/api/orders"), api("/api/flows"), api("/api/portfolio"), noms(),
      api(`/api/portfolio/courbe?periode=${encodeURIComponent(periodeCur())}`).catch(() => null)]);
    const prot = { ...(pf.protections || {}) };
    const protReal = Object.entries(pf.protections_reelles || {});
    const protRow = ([m, p]) => `<div class="row"><span>${esc(m)}</span><span class="${p.protege ? "good" : "bad"}">${p.protege ? "protégée" : "NON protégée"} · ${esc(p.etat)}${p.declencheur ? " · stop " + esc(p.declencheur) : ""}</span></div><p class="reason">${esc(p.raison)}</p>`;
    return `<button class="back" data-goto="accueil">${ICON.back}<span>Accueil</span></button>
    ${pageHead(icoBox(ICON.wallet), "Capital", "Détail financier, protections et historique", "")}
    <div class="card capital ${pf.mode === "real" ? "real" : "sim"}"><div class="cap-label">${pf.mode === "real" ? "Capital RÉEL" : "Capital FICTIF (simulation)"}</div>
      ${courbe(cb && cb.points ? cb : null, pf.historique)}
      <div class="row"><span>Valeur</span><b>${eur(pf.equity_eur)}</b></div>
      ${pnlRows(pf, "cap-")}
      <div class="row"><span>Frais cumulés ${q("frais")}</span><span>${eur(pf.frais_eur)}</span></div>
      ${rendementRows(pf, "cap-")}</div>
    ${pf.performances_avant_depart ? (() => { const a = pf.performances_avant_depart; const p0 = a.periode || {}; return `<div class="card" id="anciennes-performances"><div class="card-t">${ICON.info}<span class="grow">Période précédente (avant le nouveau départ)</span></div>
      <p class="reason">Du ${esc(jourFr(p0.debut_ms))} au ${esc(jourFr(p0.fin_ms))}. Ces résultats sont archivés à part : ils ne sont jamais additionnés à la période actuelle.</p>
      <div class="row"><span>Capital engagé</span><span>${eur(a.capital_engage_eur)}</span></div>
      <div class="row"><span>Capital final</span><span>${eur(a.capital_final_eur)}</span></div>
      <div class="row"><span>Résultat</span><b class="${cls(a.resultat_eur)}">${varTxt(a.resultat_eur, a.rendement_simple)}</b></div>
      <div class="row sub"><span>Frais · exécutions</span><span>${eur(a.frais_eur)} · ${esc(a.executions)} (${esc(a.achats)} achats, ${esc(a.ventes)} ventes)</span></div></div>`; })() : ""}
    <div class="card" id="rubrique-financiere"><div class="card-t">${ICON.server}<span class="grow">Rubrique financière secondaire</span></div>
      <div class="row"><span>Hébergement estimé ${q("hebergement")}</span><span>${eur(pf.cout_hebergement_estime_eur)}</span></div>
      <div class="row"><span>Résultat économique (après hébergement)</span><b class="${cls(pf.resultat_economique_eur)}">${eur(pf.resultat_economique_eur)}</b></div>
      <p class="reason">Calcul inchangé : résultat total moins le coût estimé du serveur.</p></div>
    ${positionsCard(pf, ui.mkCache || await api("/api/markets").catch(() => ({})))}
    ${clotureesCard(await api("/api/positions/cloturees").catch(() => null))}
    <div class="card"><div class="card-t">${ICON.shield}<span class="grow">Protections chez l'échange</span></div>${Object.entries(prot).map(protRow).join("") || `<p class="mute">Aucune position à protéger.</p>`}
      ${protReal.length ? `<p><b class="bad">Positions RÉELLES</b></p>${protReal.map(protRow).join("")}` : ""}
      <p class="reason">Une position n'est « protégée » qu'après confirmation par l'échange. Un stop-loss ne garantit pas le prix d'exécution (glissement, gaps).</p></div>
    <div class="card" id="historique"><div class="card-t">${ICON.swap}<span class="grow">Historique des transactions</span>${q("historique")}</div>${(o.fills || []).length ? o.fills.slice(0, 60).map(txRow).join("") : `<p class="mute">Aucune transaction exécutée.</p>`}</div>
    <div class="card"><div class="card-t">${ICON.layers}<span class="grow">Ordres</span></div><div class="scroll"><table><tr><th>Date</th><th>Marché</th><th>Sens</th><th>Statut</th></tr>
      ${o.intentions.slice(0, 40).map((i) => `<tr><td>${paris(i.ts)}</td><td>${esc(i.market)}</td><td>${esc(i.side)}</td><td>${esc(i.status)}${i.mode === "real" ? " · <b class=bad>réel</b>" : ""}</td></tr>`).join("")}</table></div></div>
    <div class="card"><div class="card-t">${ICON.coins}<span class="grow">Apports / retraits (manuels, détectés)</span></div>${f.length ? f.map((x) => `<div class="row"><span>${paris(x.ts)} ${esc(x.kind)} ${esc(x.amount)} ${esc(x.symbol)}</span>
      ${x.identified ? `<span class="mute">identifié</span>` : `<button class="btn warn" data-ack="${esc(x.id)}">Rapprocher</button>`}</div>`).join("") : `<p class="mute">Aucun flux externe.</p>`}</div>
    <button class="btn" id="btn-csv">Exporter les opérations (CSV)</button>
    <button class="btn" id="btn-fisc">Aide fiscale 2086 (année en cours)</button>
    <button class="btn warn" id="btn-liq">Liquidation manuelle…</button>`;
  },
  async reglages() {
    const st = lastStatus || await api("/api/status");
    const maj = await api("/api/mises_a_jour").catch(() => null);
    return `${pageHead(icoBox(ICON.settings), "Réglages", "Robot, sécurité et apparence", "")}
    <div class="card"><div class="card-t">${ICON.robot}<span class="grow">Commandes du robot</span></div>
      <div class="row"><span>État</span>${statePill(st.etat)}</div>
      <button class="btn" id="btn-pause">${ICON.pause} Pause des nouvelles entrées</button>
      <button class="btn primary" id="btn-resume">${ICON.play} Reprendre (après contrôles)</button>
      <button class="btn danger" id="btn-stop">${ICON.stop} Arrêt d'urgence</button></div>
    <div class="card"><div class="card-t">${ICON.layers}<span class="grow">Mode réel</span></div>
      <p>Le mode réel engage de l'argent réel sur Bitvavo. <b>Aucune stratégie n'est validée statistiquement</b> tant que le laboratoire ne l'indique pas. Le capital peut être intégralement perdu.</p>
      <div class="row"><span>Réel autorisé côté serveur</span><b>${st.reel_autorise_serveur ? "oui" : "non"}</b></div>
      ${st.etat === "REEL_AUTORISE" ? `<button class="btn" id="btn-unreal">Revenir en simulation</button>` : `<button class="btn danger" id="btn-real">Demander l'activation du réel…</button>`}
      <p class="reason">${ICON.info.replace("<svg", '<svg style="width:14px;height:14px;vertical-align:-2px"')} Aucun dépôt ni retrait n'est possible depuis le robot. Les apports se font manuellement sur Bitvavo.</p></div>
    <div class="card"><div class="card-t">${ICON.palette}<span class="grow">Apparence</span>${q("theme")}</div>
      <div class="seg" id="theme">${["auto", "clair", "sombre"].map((t) => `<button class="btn ${theme() === t ? "primary" : ""}" data-theme-set="${t}">${t[0].toUpperCase() + t.slice(1)}</button>`).join("")}</div></div>
    ${majCard(maj)}
    <h2>Sécurité du compte</h2>
    ${await faceIdCard()}
    ${await securityCard()}
    <div class="card"><div class="card-t">${ICON.server}<span class="grow">Serveur</span></div>
      <div class="row"><span>Bornes immuables (sha256)</span><span class="mute">${esc((st.hard_limits_sha256 || "").slice(0, 12))}</span></div>
      <div class="row"><span>Paramètres</span><span class="mute">${esc(st.version_parametres)}</span></div>
      <div class="row"><span>Disque libre</span><span>${esc(st.serveur?.disque_libre_go)} Go</span></div>
      <div class="row"><span>Charge CPU</span><span>${esc(st.serveur?.charge?.toFixed?.(2))}</span></div>
      <button class="btn" id="btn-diag">${ICON.info.replace("<svg", '<svg style="width:16px;height:16px;vertical-align:-3px"')} Diagnostic technique…</button></div>
    <button class="btn" id="btn-logout">${ICON.logout} Se déconnecter</button>`;
  },
};

// ---------------------------------------------------------------- listes filtrables (rendu partiel : la saisie garde le focus)
function marketList() {
  const m = ui.mData || {};
  const fav = store.get("favoris", []);
  const rows = filterMarkets(m.rows, { filtre: ui.mFiltre, q: ui.mQ, favoris: fav, noms: NOMS || {} });
  if (!(m.rows || []).length) return `<div class="card empty">${ICON.markets}<p>Aucune donnée de marché (moteur non démarré ?).</p></div>`;
  if (!rows.length) return `<div class="card empty"><p>${ui.mFiltre === "favoris" ? "Aucun favori : touchez ☆ sur un marché pour l'ajouter." : "Aucun marché ne correspond."}</p></div>`;
  return rows.slice(0, 80).map((r) => {
    const b = baseOf(r.market);
    const v = r.variation_24h;
    const open = ui.mOpen.has(r.market);
    const isFav = fav.includes(r.market);
    return `<div class="card" data-mk="${esc(r.market)}"><div class="tx" style="padding:0">
      <button class="mk" data-mk-open="${esc(r.market)}" aria-expanded="${open}">${coin(b)}<span class="id"><b>${esc(b)}</b><span>${esc((NOMS && NOMS[b]) || r.market)}</span></span>
        ${spark(r.sparkline, v === null || v === undefined ? undefined : v >= 0)}
        <span class="px"><b>${price(r.price)}</b><span class="${cls(v)}">${spct(v)}</span></span></button>
      <button class="icon-btn mk-graph" data-graph="${esc(r.market)}" aria-label="Graphique de ${esc(b)}">${ICON.markets}</button>
      <button class="fav ${isFav ? "on" : ""}" data-fav="${esc(r.market)}" aria-label="${isFav ? "Retirer des" : "Ajouter aux"} favoris">${isFav ? ICON.starFull : ICON.star}</button></div>
      <div class="chips"><span class="chip ${r.eligible ? "good" : "warn"}">${r.eligible ? "Éligible" : "Filtré"}</span>${(r.propositions || []).slice(0, 2).map((p) => `<span class="chip info">${esc(p.strategy)} → ${esc(p.action)}</span>`).join("")}</div>
      ${open ? `<div class="details"><div class="row"><span>${esc(r.market)} · 48 h</span>${spark(r.sparkline, v === null || v === undefined ? undefined : v >= 0)}</div>
        <button class="btn ghost" data-graph="${esc(r.market)}">${ICON.markets} Ouvrir le graphique complet</button>
        <div class="row mute"><span>Spread ${Number(r.spread_bps).toFixed(1)} bps</span><span>Vol. 24 h ${eur(r.volume_24h_eur)}</span></div>
        ${(r.reasons || []).length ? `<p class="reason">${esc(r.reasons.join(" · "))}</p>` : ""}
        ${(r.propositions || []).map((p) => `<div class="row"><span>${esc(p.strategy)} → <b>${esc(p.action)}</b></span>
          <span class="mute">risque ${Number(p.risk).toFixed(0)}/100 · confiance ${Number(p.confidence).toFixed(0)} · ${esc(p.label)}</span></div>
          ${p.reasons.length ? `<p class="reason">${esc(p.reasons.join(" · "))}</p>` : ""}`).join("") || `<p class="reason">Aucune décision du robot sur ce marché pour l'instant.</p>`}
      </div>` : ""}</div>`;
  }).join("") + (rows.length > 80 ? `<p class="reason">${rows.length - 80} autre(s) marché(s) : affiner la recherche.</p>` : "");
}

function newsTile(n) {
  const c = (n.cryptos || []).find((x) => NOMS && NOMS[String(x).toUpperCase()]);
  if (c) return `<span class="news-tile"><img src="crypto/${esc(String(c).toLowerCase())}.svg" alt="" loading="lazy"></span>`;
  const t = (n.themes || []).join(" ");
  const ic = /piratage|faillite|radiation/.test(t) ? ICON.alert : /réglementation/.test(t) ? ICON.scale : /ETF/.test(t) ? ICON.coins : ICON.news;
  return `<span class="news-tile">${ic}</span>`;
}

// Date de PUBLICATION (déclarée par la source) et date de RÉCUPÉRATION par le robot : toujours distinctes.
const dateLigne = (a) => `${a.date_publication_ms ? `Publié ${relTime(a.date_publication_ms)}` : "Date de publication inconnue"}`;
function tradNote(a) {
  const t = (a.traduction || {}).statut;
  if (t === "original_fr") return "Article en français (texte original).";
  if (t === "traduit" || t === "cache") return `Traduction automatique locale${a.traduction.moteur && t === "traduit" ? ` (${esc(a.traduction.moteur)})` : ""} : titre et extrait seulement.`;
  if (t === "rejetee") return "Traduction rejetée par le contrôle de fidélité : texte original affiché.";
  if (t === "langue_non_prise_en_charge") return "Langue non prise en charge : texte original affiché.";
  if (t === "en_attente") return "Traduction en cours : texte original affiché pour l'instant.";
  return "Traduction indisponible : texte original affiché.";
}

function newsList() {
  const n = ui.nData || {};
  if (!n.disponible) return `<div class="card empty">${ICON.news}<p>${esc(n.note || "Aucune actualité disponible.")}</p></div>`;
  const items = filterNews(n.actualites, ui.nFiltre, [...ui.held, ...store.get("favoris", [])]);
  if (!items.length) return `<div class="card empty"><p>Aucune actualité pour ce filtre.</p></div>`;
  return items.slice(0, 60).map((a) => {
    const [il, ic] = IMPACT[a.impact] || IMPACT.indetermine;
    const [pl, pc] = IMPORTANCE[a.importance] || IMPORTANCE.faible;
    const url = safeHttps(a.url);
    const open = ui.nOpen.has(a.id);
    const titre = a.titre_fr || a.titre;
    const fr = !!a.titre_fr;
    const cr = (a.cryptos || []).slice(0, 3);
    return `<article class="card news${open ? " open" : ""}" data-news="${esc(a.id)}">
      <button type="button" class="news-row" data-nx="${esc(a.id)}" aria-expanded="${open}">
        ${newsTile(a)}
        <span class="news-main"><span class="news-title"${fr ? "" : ' lang="en"'}>${esc(titre)}</span>
          <span class="news-meta"><span class="imp ${ic}">${il}</span><span class="dotimp ${pc}" title="${esc(pl)}"></span>${esc(a.source)} · ${esc(relTime(a.date_publication_ms || a.date_ms))}${cr.length ? " · " + cr.map((c) => esc(c)).join(" ") : ""}${fr ? "" : ` · <span class="vo">VO</span>`}</span></span>
        <span class="news-chev" aria-hidden="true">${ICON.chevron}</span></button>
      <div class="news-more"${open ? "" : " hidden"}>
        ${(a.resume_fr || []).length ? `<ul class="why resume">${a.resume_fr.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>` : `${a.extrait ? `<p class="news-sum" lang="en"><span class="mute">Extrait (original) :</span> ${esc(a.extrait)}</p>` : ""}`}
        <p class="reason"><b>Impact potentiel ${esc(il.toLowerCase())}</b> — ${esc(a.impact_explication || "règle non disponible pour cet article")}. Ni prévision, ni conseil.</p>
        <p class="reason"><b>Fiabilité</b> : ${esc((a.fiabilite || {}).libelle || "")}${(a.editeurs || []).length ? ` (${a.editeurs.map((e) => esc(e)).join(", ")})` : ""}</p>
        ${(a.analyse || []).length ? `<p class="reason"><b>Constats du robot</b> : ${a.analyse.map((x) => esc(x)).join(" · ")}</p>` : ""}
        <p class="reason">${dateLigne(a)}${a.date_publication_ms ? ` (${paris(a.date_publication_ms)})` : ""} · récupéré par le robot ${esc(relTime(a.date_recuperation_ms))}${a.date_recuperation_ms ? ` (${paris(a.date_recuperation_ms)})` : ""}</p>
        <p class="reason">${tradNote(a)}${fr && a.titre_fr !== a.titre ? ` Titre original : <span lang="en">« ${esc(a.titre)} »</span>` : ""}</p>
        ${url ? `<a class="link" href="${esc(url)}" target="_blank" rel="noopener noreferrer nofollow"><span>Lire l'article original</span>${ICON.external}</a>` : `<p class="reason">Lien non sécurisé (non HTTPS) : non proposé.</p>`}
      </div>
    </article>`;
  }).join("");
}

function bindLists() {
  const q = $("#mk-q");
  if (q) q.oninput = () => { ui.mQ = q.value; $("#mk-list").innerHTML = marketList(); bindListItems(); };
  document.querySelectorAll("[data-mfiltre]").forEach((b) => { b.onclick = () => { ui.mFiltre = b.dataset.mfiltre; document.querySelectorAll("[data-mfiltre]").forEach((x) => x.classList.toggle("on", x === b)); $("#mk-list").innerHTML = marketList(); bindListItems(); }; });
  document.querySelectorAll("[data-nfiltre]").forEach((b) => { b.onclick = () => { ui.nFiltre = b.dataset.nfiltre; document.querySelectorAll("[data-nfiltre]").forEach((x) => x.classList.toggle("on", x === b)); $("#news-list").innerHTML = newsList(); bindNews(); }; });
  bindNews();
  const rules = $("#btn-news-rules");
  if (rules) rules.onclick = () => { const r = (ui.nData && ui.nData.regles) || {}; sheet(`<h2>Impact et importance</h2>${Object.entries(r).map(([k, v]) => `<p class="help"><b>${esc(k[0].toUpperCase() + k.slice(1))}</b> : ${esc(v)}</p>`).join("")}`); };
  bindListItems();
}
// Actualités : chaque carte se déplie sur place (aucun rechargement, la position de lecture est conservée).
function bindNews() {
  document.querySelectorAll("[data-nx]").forEach((b) => { b.onclick = () => {
    const k = b.dataset.nx; const art = b.closest("article"); const more = art && art.querySelector(".news-more");
    if (!more) return;
    const open = more.hidden;
    more.hidden = !open; art.classList.toggle("open", open); b.setAttribute("aria-expanded", String(open));
    if (open) ui.nOpen.add(k); else ui.nOpen.delete(k);
  }; });
}

function bindListItems() {
  document.querySelectorAll("[data-mk-open]").forEach((b) => { b.onclick = () => { const k = b.dataset.mkOpen; if (ui.mOpen.has(k)) ui.mOpen.delete(k); else ui.mOpen.add(k); $("#mk-list").innerHTML = marketList(); bindListItems(); }; });
  document.querySelectorAll("[data-fav]").forEach((b) => { b.onclick = () => { store.set("favoris", toggleFavori(store.get("favoris", []), b.dataset.fav)); $("#mk-list").innerHTML = marketList(); bindListItems(); }; });
  document.querySelectorAll("[data-graph]").forEach((b) => { b.onclick = () => { ui.gMk = b.dataset.graph; ui.gData = null; go("graphique"); }; });
  document.querySelectorAll("#view img.coin, #view .news-tile img").forEach((i) => !LIES.has(i) && LIES.add(i) && i.addEventListener("error", () => { i.replaceWith(Object.assign(document.createElement("span"), { className: "coin badge", textContent: "?" })); }, { once: true }));
}

// Compte propriétaire (phase 8) : double authentification, codes de récupération, appareils connectés.
// Les sessions sont tenues par le SERVEUR : chaque appareil voit le même robot, les mêmes données, en direct.
async function securityCard() {
  const c = await api("/api/compte");
  const devs = (c.appareils || []).map((d) => `<div class="row"><span>${esc(d.appareil)}${d.actuelle ? " · <b>cet appareil</b>" : ""}<br><span class="mute">vu ${paris(d.vue_ms)} · ${esc(d.ip)}</span></span>
    ${d.actuelle ? "" : `<button class="btn warn" data-revoke="${esc(d.id)}">Déconnecter</button>`}</div>`).join("");
  return `<div class="card"><div class="card-t">${ICON.shield}<span class="grow">Sécurité du compte</span></div>
    <div class="row"><span>Identifiant</span><b class="${c.identifiant_configure ? "good" : "warn"}">${c.identifiant_configure ? "Configuré ✓" : "non configuré (scripts/set_password.py)"}</b></div>
    <div class="row"><span>Double authentification</span>${c.active ? `<b class="good">active ✓</b>` : `<b class="bad">inactive</b>`}</div>
    ${c.second_facteur_bloque ? `<p class="bad">Second facteur BLOQUÉ : ${esc(c.echecs_second_facteur_24h)} codes faux en 24 h avec le bon mot de passe. Quelqu'un connaît probablement votre mot de passe : changez-le sur le serveur (scripts/revoquer_acces.sh --mot-de-passe), puis débloquez (scripts/compte_admin.py --debloquer-2fa).</p>`
      : c.echecs_second_facteur_24h ? `<p class="warn">${esc(c.echecs_second_facteur_24h)} code(s) faux en 24 h avec le bon mot de passe.</p>` : ""}
    ${c.active ? `<div class="row"><span>Codes de récupération restants</span><b class="${c.codes_recuperation_restants < 3 ? "bad" : ""}">${esc(c.codes_recuperation_restants)}</b></div>
      <button class="btn" id="btn-2fa-codes">Nouveaux codes de récupération…</button>
      <button class="btn warn" id="btn-2fa-off">Désactiver la double authentification…</button>`
    : `<p class="reason">${ICON.lock.replace("<svg", '<svg style="width:14px;height:14px;vertical-align:-2px"')} Recommandé : un code à 6 chiffres (application « Mots de passe » de l'iPhone, Google Authenticator, 2FAS…) sera demandé à chaque connexion et pour les actions sensibles.</p>
      <button class="btn primary" id="btn-2fa-on">Activer la double authentification…</button>`}
  </div>
  <div class="card"><div class="card-t">${ICON.layers}<span class="grow">Appareils connectés</span></div>${devs || `<p class="mute">Aucun.</p>`}
    <p class="mute">Session : ${esc(c.duree_session_h)} h au plus, fermée après ${esc(c.inactivite_max_h)} h d'inactivité. Un nouveau mot de passe ferme toutes les sessions.</p>
    ${(c.appareils || []).length > 1 ? `<button class="btn warn" id="btn-revoke-others">Déconnecter tous les autres appareils</button>` : ""}</div>`;
}

function showRecovery(codes, note) {
  sheet(`<h2>Codes de récupération</h2><p class="warn">${esc(note)}</p>
    <pre class="codes">${codes.map(esc).join("\n")}</pre>
    <p class="help">À utiliser à la place du code à 6 chiffres si le téléphone est perdu. Conservez-les hors de l'iPhone (papier, gestionnaire de mots de passe).</p>`, "J'ai noté les codes");
}

function bindSecurity() {
  const on = (id, fn) => { const el = document.getElementById(id); if (el) el.onclick = async () => {
    if (el.dataset.occupe) return;  // PATCH 12 : pas de double pression
    el.dataset.occupe = "1"; el.setAttribute("aria-busy", "true");
    try { await run(fn); } finally { delete el.dataset.occupe; el.removeAttribute("aria-busy"); }
  }; };
  on("btn-2fa-on", async () => {
    sheet(`<h2>Activer la double authentification</h2><input id="tfa-pw" type="password" placeholder="Mot de passe" autocomplete="current-password">
      <button class="btn primary" id="tfa-next">Continuer</button>`, "Annuler");
    $("#tfa-next").onclick = () => run(async () => {
      const b = await post("/api/compte/2fa/debut", { password: $("#tfa-pw").value });
      sheet(`<h2>1. Ajouter le compte dans l'application</h2>
        <p><a class="btn primary" href="${esc(b.uri)}">Ouvrir dans l'application d'authentification</a></p>
        <p class="help">Ou saisir la clé à la main (compte « Nelyqor », type « basé sur le temps ») :</p><pre class="codes">${esc(b.secret.replace(/(.{4})/g, "$1 ").trim())}</pre>
        <h2>2. Recopier le code affiché</h2><input id="tfa-code" inputmode="numeric" autocomplete="one-time-code" placeholder="Code à 6 chiffres">
        <button class="btn primary" id="tfa-ok">Vérifier et activer</button>`, "Annuler");
      $("#tfa-ok").onclick = () => run(async () => {
        const r = await post("/api/compte/2fa/confirmer", { code: $("#tfa-code").value });
        showRecovery(r.codes_recuperation, r.note); render();
      });
    });
  });
  const reauthSheet = (title, warn, label, path, after) => {
    sheet(`<h2>${esc(title)}</h2>${warn ? `<p class="warn">${esc(warn)}</p>` : ""}<input id="ra-pw" type="password" placeholder="Mot de passe" autocomplete="current-password">
      <input id="ra-code" inputmode="numeric" autocomplete="one-time-code" placeholder="Code à 6 chiffres ou code de récupération">
      <button class="btn danger" id="ra-go">${esc(label)}</button>`, "Annuler");
    $("#ra-go").onclick = () => run(async () => { after(await post(path, { password: $("#ra-pw").value, code: $("#ra-code").value })); });
  };
  on("btn-2fa-codes", () => reauthSheet("Nouveaux codes de récupération", "Les anciens codes ne fonctionneront plus.", "Générer", "/api/compte/2fa/codes",
    (r) => { showRecovery(r.codes_recuperation, r.note); render(); }));
  on("btn-2fa-off", () => reauthSheet("Désactiver la double authentification", "Le compte ne sera plus protégé que par le mot de passe. Les autres appareils seront déconnectés.", "Désactiver", "/api/compte/2fa/desactiver",
    () => { sheet("<p>✔ Double authentification désactivée.</p>"); render(); }));
  on("btn-revoke-others", async () => { const r = await post("/api/compte/appareils/revoquer_autres"); sheet(`<p>✔ ${esc(r.fermees)} autre(s) appareil(s) déconnecté(s).</p>`); render(); });
  document.querySelectorAll("[data-revoke]").forEach((b) => { b.onclick = () => run(async () => {
    const r = await post("/api/compte/appareils/revoquer", { id: b.dataset.revoke }); sheet(`<p>${r.ok ? "✔ Appareil déconnecté." : "✖ Déjà déconnecté."}</p>`); render();
  }); });
}

// PATCH 12 : chaque ouverture de la feuille a un numéro ; une commande en attente ne met à jour QUE sa propre feuille
// (une feuille ouverte entre-temps — confirmation de l'arrêt d'urgence notamment — n'est jamais écrasée)
let feuilleNo = 0;
function toast(html) {
  let t = $("#toast");
  if (!t) { t = document.createElement("div"); t.id = "toast"; t.setAttribute("role", "status"); document.body.appendChild(t); }
  t.innerHTML = html; t.hidden = false; clearTimeout(toast.h); toast.h = setTimeout(() => { t.hidden = true; }, 6000);
}
function sheet(html, close = "Fermer") {
  feuilleNo++;
  const s = $("#sheet"); s.innerHTML = `<div role="dialog" aria-modal="true">${html}<button class="btn" id="sheet-close">${esc(close)}</button></div>`; s.hidden = false;
  $("#sheet-close").onclick = () => { s.hidden = true; };
}

// Apparence : auto (réglage de l'iPhone), clair ou sombre ; préférence locale seulement (confort, non sensible).
function theme() { try { return localStorage.getItem("theme") || "auto"; } catch (_) { return "auto"; } }
function applyTheme(t) {
  if (t === "clair") document.documentElement.dataset.theme = "light";
  else if (t === "sombre") document.documentElement.dataset.theme = "dark";
  else delete document.documentElement.dataset.theme;
}
applyTheme(theme());

// Arrêt d'urgence : UN geste (bouton STOP toujours visible) puis UNE confirmation explicite.
function askStop(cmd) {
  sheet(`<h2 class="bad">Arrêt d'urgence</h2>
    <p class="help">Le robot n'ouvrira plus <b>aucune nouvelle position</b>, immédiatement.</p>
    <p class="help">Les positions déjà ouvertes gardent leurs protections ; rien n'est vendu (pour tout vendre : « Liquidation manuelle », page Capital depuis l'accueil). Si le réel était actif, il est suspendu.</p>
    <button class="btn danger big" id="stop-confirm">Oui, arrêter maintenant</button>`, "Annuler");
  $("#stop-confirm").onclick = () => { sheet(`<p>Envoi de l'arrêt d'urgence au robot…</p>`); run(() => cmd("/api/control/emergency_stop")); };
}

const cmdsEnCours = new Set();
async function run(fn) { try { await fn(); } catch (e) { if (e.message !== "auth") sheet(`<p class="bad">${esc(e.message)}</p>`); } }

// PATCH 12 — navigation : l'onglet réagit à la pression (< 100 ms), la page s'affiche aussitôt depuis les dernières
// données en mémoire (avec leur âge), puis se met à jour SANS être reconstruite si rien n'a changé ; la position de
// défilement de chaque onglet est conservée ; un rendu plus récent annule toujours un rendu plus ancien.
const scrollPar = {};
let dernierHtml = "";
let generation = 0;
let essaisErreur = 0;
function go(t) {
  if (tab !== t) scrollPar[tab] = window.scrollY;
  tab = t;
  render({ nav: true });
}
function utilisateurOccupe() {
  const a = document.activeElement;
  return !$("#sheet").hidden || (a && a.closest && a.closest("#view") && /^(INPUT|TEXTAREA|SELECT)$/.test(a.tagName))
    || !!document.querySelector(".pos-chart-wrap.fs");
}
async function render(o = {}) {
  const gen = ++generation, t = tab;
  const nav = t === "capital" || t === "position" || t === "portefeuilles" || t === "bilan" ? "accueil" : t === "radar" ? "ia" : t === "graphique" ? "marches" : t;
  document.querySelectorAll(".tabs [data-tab]").forEach((b) => b.classList.toggle("on", b.dataset.tab === nav));
  const attente = o.nav ? setTimeout(() => { if (gen === generation) { dernierHtml = ""; $("#view").innerHTML = `<div class="card squelette" aria-busy="true"><span></span><span></span><span></span></div>`; window.scrollTo(0, 0); } }, 90) : null;
  rapide = !o.frais; aRelire = []; ageAffiche = 0;
  let html;
  try { html = await views[t](); } catch (e) {
    clearTimeout(attente); rapide = false;
    if (gen === generation && e.message !== "auth") {
      // PATCH 17 (P0) : jamais d'écran bloqué — l'erreur est affichée et un nouvel essai part tout seul (2, 3, 5 puis 8 s ;
      // aussitôt quand le réseau revient)
      essaisErreur = Math.min(essaisErreur + 1, 4);
      const dans = [2, 3, 5, 8][essaisErreur - 1];
      dernierHtml = "";
      $("#view").innerHTML = `<div class="card bad" role="alert"><p>Impossible d'afficher cette page : ${esc(e.message)}.</p>
        <p class="mute">Nouvel essai automatique dans ${dans} s. Les autres onglets restent utilisables.</p>
        <button class="btn ghost" id="err-relire">Réessayer maintenant</button></div>`;
      const b = $("#err-relire"); if (b) b.onclick = () => render({ frais: true });
      setTimeout(() => { if (gen === generation && tab === t && visible()) render({ frais: true }); }, dans * 1000);
    }
    return;
  }
  essaisErreur = 0;
  clearTimeout(attente);
  const relire = aRelire, age = ageAffiche; rapide = false;
  if (gen !== generation) return;                          // une navigation plus récente a eu lieu : on l'ignore
  if (relire.length) html = `<div class="fraicheur" id="fraicheur" role="status">Données d'il y a ${Math.round(age / 1000)} s — actualisation…</div>${html}`;
  const v = $("#view"), y = o.nav ? (scrollPar[t] || 0) : window.scrollY;
  if (dernierHtml !== html || !v.firstChild) {          // rien de changé : rien de reconstruit
    // PATCH 17 : rafraîchissement de fond -> seules les cartes modifiées sont remplacées (graphiques, dépliants et
    // défilement des cartes inchangées conservés) ; navigation -> page neuve
    if (o.fond && v.firstChild) remplacerModifie(v, html); else v.innerHTML = html;
    dernierHtml = html; bind(); purgerGeo();
  }
  window.scrollTo(0, y);
  if (t === "portefeuilles" && ui.pfCible && o.nav) {   // carte touchée sur l'accueil : son portefeuille est affiché
    const el = document.getElementById(`pf-${ui.pfCible}`); ui.pfCible = null;
    if (el) el.scrollIntoView({ block: "start" });
  }
  if (relire.length) Promise.allSettled(relire).then(() => {
    if (gen === generation && tab === t && !utilisateurOccupe()) render({ frais: true });
    else if (gen === generation) { const f = $("#fraicheur"); if (f) f.textContent = "Nouvelles données disponibles — elles s'afficheront à la prochaine action."; }
  });
  if (o.nav && !prechargeFait) { prechargeFait = true; setTimeout(precharger, 1500); }
}
// PATCH 17 — mise à jour en place : une carte (enfant direct de #view) n'est remplacée que si son HTML a changé
function remplacerModifie(v, html) {
  const t = document.createElement("template"); t.innerHTML = html;
  const neufs = [...t.content.childNodes], anciens = [...v.childNodes];
  const cle = (n) => `${n.nodeName}#${n.id || ""}`;
  if (neufs.length !== anciens.length || neufs.some((n, i) => cle(n) !== cle(anciens[i]))) { v.replaceChildren(t.content); return; }
  neufs.forEach((n, i) => { const a = anciens[i]; if ((a.nodeType === 1 ? a.outerHTML !== n.outerHTML : a.textContent !== n.textContent)) a.replaceWith(n); });
}
// PATCH 12 — préchargement raisonnable (une seule fois, en arrière-plan, une requête à la fois) des pages principales
let prechargeFait = false;
async function precharger() {
  if (demo) return;
  for (const p of ["/api/markets", "/api/actualites", "/api/robot", "/api/laboratoire", "/api/mises_a_jour", "/api/compte"]) {
    if (!CACHE.has(p)) { try { await charger(p); } catch (_) { /* réseau : la page chargera à la demande */ } }
  }
}

// PATCH 17 : fonction de module (avant : créée dans bind(), donc le bouton flottant STOP n'était relié qu'après un
// PREMIER rendu réussi — si la première page échouait, STOP ne faisait rien)
async function cmd(path, body) {
  // PATCH 12 : une même commande n'est jamais envoyée deux fois en parallèle (double pression) ; l'arrêt d'urgence,
  // prioritaire, n'est jamais bloqué par une autre commande en cours
  if (path !== "/api/control/emergency_stop" && cmdsEnCours.has(path)) return;
  cmdsEnCours.add(path);
  try {
    sheet(`<p class="attente" aria-busy="true">⏳ Envoi au robot…</p>`);
    let mien = feuilleNo;
    const aMoi = () => mien === feuilleNo && !$("#sheet").hidden;
    const r = await post(path, body);
    if (!demo && aMoi()) { sheet(`<p class="attente" aria-busy="true">⏳ Commande reçue par le serveur — en attente de la confirmation du moteur…</p><p class="mute">Rien n'est considéré comme fait tant que le moteur ne l'a pas confirmé.</p>`); mien = feuilleNo; }
    const res = demo ? r : await waitCommand(r.command_id);
    const txt = `<p>${res.ok ? "✔ Fait" : "✖ Refusé"}</p>${(res.reasons || []).map((x) => `<p class="reason">${esc(x)}</p>`).join("")}${res.note ? `<p class="mute">${esc(res.note)}</p>` : ""}`;
    if (aMoi()) sheet(txt); else toast(txt);  // une autre feuille (ex. arrêt d'urgence) est ouverte : on ne l'écrase pas
  } finally { cmdsEnCours.delete(path); }
  render({ frais: true });
}

// PATCH 17 — diagnostic intégré (lecture seule, aucun secret) : chaque point dit « ok », « attention » ou « problème »
function diagnosticHtml(d) {
  const ligne = (lib, val, etat = "") => `<div class="row"><span>${esc(lib)}</span><b class="${etat}">${esc(val ?? "—")}</b></div>`;
  const s = (x) => (x == null ? "—" : x < 120 ? `${Math.round(x)} s` : `${Math.round(x / 60)} min`);
  const m = d.moteur_principal || {}, dn = d.donnees_de_marche || {}, b = d.bitvavo || {}, ws = b.websocket, e = d.moteur_essai || {},
    p = d.protections || {}, v = d.version || {}, r = d.ressources || {};
  return `<h2>Diagnostic technique</h2><p class="mute">${esc(d.t)} · ${esc(d.note)}</p>
    <h3>Version en service</h3>${ligne("Version", v.version)}${ligne("Commit de l'image en service", v.commit_en_service)}
    ${ligne("Commit du dépôt sur le serveur", v.commit_du_depot ?? "inconnu")}
    ${ligne("Cohérence", v.coherent === null ? "non vérifiable" : v.coherent ? "identiques" : "DIFFÉRENTS : mise à jour incomplète ?", v.coherent === false ? "bad" : v.coherent ? "good" : "")}
    ${v.mise_a_jour_en_cours ? ligne("Mise à jour", "en cours", "warn") : ""}
    <h3>Moteur principal</h3>${ligne("État", m.vivant ? "vivant" : "silencieux", m.vivant ? "good" : "bad")}
    ${ligne("Dernier signe de vie", s(m.dernier_battement_age_s))}${ligne("Dernier cycle terminé", s(m.dernier_cycle_age_s), m.boucle_figee ? "bad" : "")}
    ${ligne("Mode", m.mode === "real" ? "RÉEL" : "simulation", m.mode === "real" ? "bad" : "")}${ligne("Marchés suivis", m.marches_suivis)}
    ${ligne("Dernière erreur", m.derniere_erreur ? `${m.derniere_erreur.type} · ${m.derniere_erreur.date}` : "aucune", m.derniere_erreur ? "warn" : "good")}
    ${m.bougies_non_relues ? ligne("Relectures de bougies en échec (depuis le démarrage)", m.bougies_non_relues, "warn") : ""}
    ${ligne("Dernière décision d'achat évaluée", m.derniere_decision_age_s == null ? "aucune depuis le démarrage" : `il y a ${s(m.derniere_decision_age_s)}`, m.derniere_decision_age_s == null || m.derniere_decision_age_s > 300 ? "bad" : "good")}
    ${m.duree_derniere_decision_s != null ? ligne("Durée de la dernière décision", s(m.duree_derniere_decision_s)) : ""}
    ${(m.erreurs_isolees?.positions || []).length ? ligne("Positions en erreur (gestion)", m.erreurs_isolees.positions.join(", "), "warn") : ""}
    ${(m.erreurs_isolees?.analyse || []).length ? ligne("Marchés non analysés (erreur)", m.erreurs_isolees.analyse.join(", "), "warn") : ""}
    ${ligne("Disque du moteur", m.disque && m.disque.niveau ? `${m.disque.niveau} · ${m.disque.libre_mo ?? "?"} Mo libres` : "—", m.disque && m.disque.ecritures_suspendues ? "bad" : "")}
    <h3>Données de marché et Bitvavo</h3>${ligne("Données", dn.donnees_fraiches ? "fraîches" : "PÉRIMÉES", dn.donnees_fraiches ? "good" : "bad")}
    ${ligne("Âge de la dernière donnée", s(dn.donnees_age_s))}${ligne("Seuil de fraîcheur", s(dn.seuil_fraicheur_s))}
    ${ligne("Lecture des prix (REST)", b.lecture_des_prix, b.lecture_des_prix === "ok" ? "good" : "bad")}${b.flux_fige ? ligne("Flux", "figé", "bad") : ""}
    ${ws ? `${ligne("WebSocket", ws.connecte ? (ws.vivant ? "connecté" : "connecté, silencieux") : "déconnecté", ws.connecte && ws.vivant ? "good" : "warn")}${ligne("Dernier message WebSocket", s(ws.dernier_message_age_s))}${ligne("Reconnexions", ws.reconnexions)}` : ligne("WebSocket", "non utilisé")}
    <h3>Moteur d'essai (isolé)</h3>${e.demarre ? `${ligne("Résultats", e.perime ? "périmés" : "à jour", e.perime ? "warn" : "good")}${ligne("Âge", s(e.age_s))}${ligne("Portefeuilles", e.portefeuilles)}${ligne("Additionné au principal", "jamais")}` : `<p class="mute">${esc(e.note)}</p>`}
    <h3>Protections</h3>${ligne("Positions suivies", p.positions_suivies)}
    ${ligne("Non protégées", (p.non_protegees || []).length ? p.non_protegees.join(", ") : "aucune", (p.non_protegees || []).length ? "bad" : "good")}
    ${ligne("Alertes « protection » (24 h)", p.alertes_arret_protection_24h, p.alertes_arret_protection_24h ? "warn" : "")}
    <h3>Ressources du serveur</h3>${ligne("Disque libre", `${r.disque_libre_go} Go / ${r.disque_total_go} Go`, r.disque_libre_go < 3 ? "bad" : "")}
    ${ligne("Charge (1 min)", r.charge_1min)}${r.memoire_go ? ligne("Mémoire disponible", `${r.memoire_go.MemAvailable ?? "?"} Go / ${r.memoire_go.MemTotal ?? "?"} Go`) : ""}
    ${ligne("Réel autorisé côté serveur", d.reel && d.reel.autorise_cote_serveur ? "oui" : "non", d.reel && d.reel.autorise_cote_serveur ? "bad" : "good")}
    <h3>Dernières alertes</h3>${(d.dernieres_alertes || []).map((a) => `<p class="reason"><b>${esc(a.date)}</b> · ${esc(a.type)} — ${esc(a.message)}</p>`).join("") || `<p class="mute">Aucune.</p>`}`;
}

// PATCH 30 — accès rapide au bilan depuis l'accueil (la barre de navigation n'est pas surchargée)
function carteBilan(bq) {
  const p = bq && (bq.provisoire || (bq.finaux || [])[0]);
  return `<button type="button" class="card bq-lien" data-goto="bilan"><div class="card-t">${ICON.scale}<span class="grow">Bilan du jour et vidéo TikTok</span>${ICON.chevron}</div>
    ${p ? `<div class="row"><span class="mute">${esc(p.statut === "provisoire" ? "Aujourd'hui (en cours)" : p.jour)} · ${esc(p.achats ?? 0)} achats · ${esc(p.ventes ?? 0)} ventes</span><b class="${cls(p.performance_eur)}">${esc(fEur(p.performance_eur))} <span class="mute">${esc(fPct(p.performance_pct))}</span></b></div>` : `<p class="mute">Premier bilan calculé quelques minutes après la mise à jour.</p>`}</button>`;
}

function bindBilan() {
  document.querySelectorAll("[data-bq-jour]").forEach((b) => { b.onclick = () => { ui.bqJour = b.dataset.bqJour; ui.bqOuvert = false; dernierHtml = ""; render({ frais: true }); }; });
  const v = $("#bq-video");
  if (v) v.onclick = () => { ui.bqOuvert = true; const d = $("#bq-dossier"); if (d) { d.hidden = false; d.scrollIntoView({ behavior: "smooth", block: "start" }); } };
  const etat = (t) => { const e = $("#bq-etat"); if (e) e.textContent = t; };
  const c = $("#bq-copier");
  if (c) c.onclick = async () => {        // une seule pression ; geste utilisateur conservé (iPhone)
    const ok = await copier(ui.bq.dossier_video.consigne_claude);
    etat(ok ? "Consigne copiée : collez-la dans Claude pour générer la vidéo." : "Copie impossible sur cet appareil : utilisez « Exporter le dossier vidéo » (fichier consigne_claude.txt).");
  };
  const x = $("#bq-export");
  if (x) x.onclick = () => run(async () => {
    if (x.dataset.occupe) return;
    x.dataset.occupe = "1"; etat("Préparation des fichiers et des graphiques…");
    try {
      const z = await exporter(ui.bq, courbeDe);
      const res = await partager(z.blob, z.nom);
      etat(`${z.n} fichiers (${res})${z.notes.length ? " · " + z.notes.join(" ; ") : ""}.`);
    } finally { delete x.dataset.occupe; }
  });
  document.querySelectorAll("[data-bq-graph]").forEach((b) => { b.onclick = () => run(async () => {
    const o = ui.bq.bilan.operations[Number(b.dataset.bqGraph)], zone = document.getElementById(`bq-g-${b.dataset.bqGraph}`);
    zone.innerHTML = `<p class="mute" aria-busy="true">Chargement de la courbe…</p>`;
    const cv = await toileOperation(o, "", courbeDe);
    zone.innerHTML = cv ? `<img class="bq-img" alt="Courbe de ${esc(o.marche)} avec l'achat et la vente" src="${cv.toDataURL("image/png")}">` : `<p class="mute">Historique de prix couvrant cette opération indisponible (aucune courbe inventée).</p>`;
  }); });
}

function bind() {
  bindGraphes();
  bindBilan();
  bindInvTous();
  const on = (id, fn) => { const el = document.getElementById(id); if (el) el.onclick = async () => {
    if (el.dataset.occupe) return;  // PATCH 12 : pas de double pression
    el.dataset.occupe = "1"; el.setAttribute("aria-busy", "true");
    try { await run(fn); } finally { delete el.dataset.occupe; el.removeAttribute("aria-busy"); }
  }; };
  document.querySelectorAll("#btn-stop").forEach((b) => { b.onclick = () => askStop(cmd); });
  if ($("#btn-diag")) $("#btn-diag").onclick = () => { sheet(`<p class="attente" aria-busy="true">Lecture du diagnostic…</p>`, "Fermer"); run(async () => sheet(diagnosticHtml(await api("/api/diagnostic", { frais: true })), "Fermer")); };
  $("#fab-stop").onclick = () => askStop(cmd);
  document.querySelectorAll("[data-goto]").forEach((b) => { b.onclick = () => go(b.dataset.goto); });
  document.querySelectorAll("[data-theme-set]").forEach((b) => { b.onclick = () => {
    try { localStorage.setItem("theme", b.dataset.themeSet); } catch (_) { /* navigation privée */ }
    applyTheme(b.dataset.themeSet); render();
  }; });
  bindHelp($("#view"));
  bindCourbe();
  bindPosition();
  bindGraphiqueMarche();
  bindMc();
  if (!$("#g-chart") && !$("#pos-chart") && !$("#p-chart")) { arreterFlux(); if (ui.courbe) { ui.courbe.h.detruire(); ui.courbe = null; } }   // plus aucun graphique affiché : flux fermé
  document.querySelectorAll("[data-radar-mode]").forEach((b) => { b.onclick = () => run(() => cmd("/api/control/radar_mode", { mode: b.dataset.radarMode })); });
  document.querySelectorAll("[data-baleines-mode]").forEach((b) => { b.onclick = () => run(() => cmd("/api/control/baleines_mode", { mode: b.dataset.baleinesMode })); });
  bindMaj(cmd);
  bindFaceId(cmd);
  bindSecurity();
  bindLists();
  // ---- onglet Stratégies : profil, piliers, filtres validés, capital fictif
  document.querySelectorAll("[data-pil]").forEach((b) => { b.onclick = () => run(async () => {
    const m = b.dataset.pil;
    const d = await api(`/api/robot/piliers/${encodeURIComponent(m)}`);
    if (!d || !d.disponible) return sheet(`<h2>${esc(m)}</h2><p class="mute">${esc((d && d.raison) || "Analyse indisponible.")}</p>`);
    const blk = (t, x) => `<div class="pil"><h3><span>${t}</span><span class="pill ${x.lecture === "favorable" ? "ok" : x.lecture === "défavorable" ? "inc" : "neutral"}">${esc(x.lecture)}</span></h3><ul class="why">${(x.constats || []).map((c) => `<li>${esc(c)}</li>`).join("")}</ul></div>`;
    sheet(`<h2>${coin(m, true)} ${esc(m)} — trois piliers</h2>${blk("1. Graphique et technique", d.technique)}${blk("2. Mathématique et statistique", d.statistique)}${blk("3. Historique propre à la crypto", d.historique)}
      <p class="reason">Synthèse : <b>${esc(d.synthese.lecture)}</b> — ${esc(d.synthese.note)}.</p>`);
  }); });
  document.querySelectorAll("[data-filtre]").forEach((b) => { b.onclick = () => run(async () => {
    const cur = new Set((ui.robot && ui.robot.filtres_actifs) || []);
    if (b.dataset.on === "1") cur.delete(b.dataset.filtre); else cur.add(b.dataset.filtre);
    await cmd("/api/control/filtres", { filtres: [...cur] });
  }); });
  on("btn-apport", async () => {
    const v = String($("#apport-montant").value || "").trim().replace(/\s/g, "");
    if (!/^[0-9]{1,6}([.,][0-9]{1,2})?$/.test(v) || Number(v.replace(",", ".")) < 1) return sheet(`<p class="bad">Montant invalide (de 1 à 100 000 € fictifs, deux décimales au plus).</p>`);
    sheet(`<h2>Ajouter ${esc(v)} € fictifs ?</h2><p>Ces euros n'existent pas : c'est un apport à la SIMULATION seulement.</p><p class="reason">Historique, pertes et performances conservés. Le rendement exclut cet apport.</p>
      <button class="btn primary" id="apport-go">Confirmer l'apport fictif</button>`, "Annuler");
    $("#apport-go").onclick = () => run(() => cmd("/api/control/capital_fictif", { montant: v, confirmation: true }));
  });
  on("btn-exp-on", async () => {
    sheet(`<h2>Autoriser le mode expérimental ?</h2><p>SIMULATION seulement : les stratégies expérimentales pourront faire des achats fictifs <b>sans rentabilité démontrée</b> (elles perdent au laboratoire).</p><p class="reason">Exposition expérimentale ≤ 10 % du portefeuille fictif, 3 positions au plus, stop à chaque achat. Garde principale inchangée. Aucun argent réel, aucun ordre réel.</p>
      <button class="btn primary" id="exp-go">Je confirme : simulation seulement</button>`, "Annuler");
    $("#exp-go").onclick = () => run(() => cmd("/api/control/experimental", { actif: true, confirmation: true, autorisation_proprietaire: true }));
  });
  on("btn-exp-off", () => cmd("/api/control/experimental", { actif: false }));
  on("btn-xpl-on", async () => {
    sheet(`<h2>Activer l'exploration contrôlée ?</h2><p>SIMULATION seulement : des signaux refusés <b>uniquement</b> parce que le seuil statistique n'est pas atteint pourront être achetés fictivement, <b>sans rentabilité démontrée</b>.</p><p class="reason">5 à 10 € par position, 50 € et 3 positions expérimentales au plus, stop à chaque achat. Historique insuffisant, espérance négative, liquidité, données périmées et erreurs techniques restent refusés. Seuil du moteur principal inchangé. Aucun argent réel, aucun ordre réel.</p>
      <button class="btn primary" id="xpl-go">Je confirme : simulation seulement</button>`, "Annuler");
    $("#xpl-go").onclick = () => run(() => cmd("/api/control/exploration", { actif: true, confirmation: true }));
  });
  on("btn-xpl-off", () => cmd("/api/control/exploration", { actif: false }));
  on("btn-pause", () => cmd("/api/control/pause"));
  on("btn-resume", async () => {
    const r = await post("/api/control/resume"); const res = demo ? r : await waitCommand(r.command_id);
    if (res.needs_signature !== "resume_real") { sheet(`<p>${res.ok ? "✔ Fait" : "✖ Refusé"}</p>${(res.reasons || []).map((x) => `<p class="reason">${esc(x)}</p>`).join("")}`); render(); return; }
    // reprise vers le RÉEL : réactivation signée par le propriétaire (mot de passe -> signature locale)
    sheet(`<h2>Reprise vers le mode réel</h2><p class="bad">La reprise réactive le trading en argent réel.</p>
      <input id="rs-sp" type="password" placeholder="Phrase de signature (jamais envoyée)" autocomplete="off">
      <button class="btn danger" id="rs-go">Signer et reprendre</button>`);
    $("#rs-go").onclick = () => run(async () => {
      const sig = await signed("resume_real", { reprise: "reel" }, $("#rs-sp").value);
      await cmd("/api/control/resume", sig);
    });
  });
  on("btn-unreal", () => cmd("/api/control/deactivate_real"));
  on("btn-logout", async () => { await post("/api/logout"); sessionStorage.removeItem("csrf"); showLogin(); });
  on("btn-csv", async () => {
    if (demo) return sheet("<p>Indisponible en démo.</p>");
    // téléchargement par fetch + blob : jamais de navigation vers /api/* (une réponse HTML piégée de l'API ne s'exécute pas)
    const r = await fetch("/api/export/operations.csv", { credentials: "same-origin" });
    const a = document.createElement("a"); a.href = URL.createObjectURL(new Blob([await r.text()], { type: "text/csv" }));
    a.download = "operations.csv"; a.click(); URL.revokeObjectURL(a.href);
  });
  on("btn-fisc", async () => { const r = await api(`/api/export/fiscal?year=${new Date().getFullYear()}`); sheet(`<h2>Aide 2086</h2><div class="row"><span>Total prix de cession</span><b>${eur(r.total_prix_cession)}</b></div><div class="row"><span>Plus-values</span><b>${eur(r.total_plus_values)}</b></div><div class="row"><span>Sous le seuil de 305 €</span><b>${r.sous_seuil_305 ? "oui" : "non"}</b></div><p class="reason">${esc(r.avertissement)}</p><p class="reason">${esc(r.note_valorisation)}</p>`); });
  document.querySelectorAll("[data-ack]").forEach((b) => { b.onclick = () => run(async () => {
    const body = { flow_id: b.dataset.ack, note: "rapproché depuis l'iPhone" };
    const r = await post("/api/control/ack_flow", body); const res = demo ? r : await waitCommand(r.command_id);
    if (res.needs_signature !== "ack_flow") { sheet(`<p>${res.ok ? "✔ Fait" : "✖ Refusé"}</p>${(res.reasons || []).map((x) => `<p class="reason">${esc(x)}</p>`).join("")}`); render(); return; }
    // flux RÉEL : le rapprochement modifie la comptabilité, signature du propriétaire exigée (phase 5)
    sheet(`<h2>Rapprocher un flux réel</h2><p class="warn">Le mouvement sera intégré au journal du compte réel.</p>
      <input id="ack-sp" type="password" placeholder="Phrase de signature (jamais envoyée)" autocomplete="off">
      <button class="btn danger" id="ack-go">Signer et rapprocher</button>`);
    $("#ack-go").onclick = () => run(async () => {
      const sig = await signed("ack_flow", { flow_id: body.flow_id }, $("#ack-sp").value);
      await cmd("/api/control/ack_flow", { ...body, ...sig });
    });
  }); });
  on("btn-liq", async () => {
    const r = await post("/api/control/liquidation_estimate"); const res = demo ? r : await waitCommand(r.command_id);
    const est = res.estimate;
    sheet(`<h2>Liquidation manuelle</h2><p class="warn">Vend toutes les positions au marché. Distinct de l'arrêt d'urgence.</p>
      ${(est?.lignes || []).map((l) => `<div class="row"><span>${esc(l.market)}</span><span>${eur(l.net_eur)} net (frais ${eur(l.frais_eur)})${l.poussiere_invendable ? " · poussière" : ""}</span></div>`).join("") || "<p>Aucune position.</p>"}
      <div class="row"><span>Total estimé</span><b>${eur(est?.net_total_eur)}</b></div><p class="reason">${esc(est?.avertissement)}</p>
      <input id="liq-pw" type="password" placeholder="Mot de passe" autocomplete="current-password"><input id="liq-code" inputmode="numeric" autocomplete="one-time-code" placeholder="Code à 6 chiffres (si double authentification)"><input id="liq-sp" type="password" placeholder="Phrase de signature (jamais envoyée)" autocomplete="off"><input id="liq-cf" placeholder="Tapez LIQUIDER">
      <button class="btn danger" id="liq-go">Confirmer la liquidation</button>`);
    $("#liq-go").onclick = () => run(async () => {
      const fields = { confirmation: $("#liq-cf").value, estimate_id: est?.id || "", mode: est?.mode || "" };
      const sig = await signed("liquidation_confirm", fields, $("#liq-sp").value, $("#liq-pw").value);
      await cmd("/api/control/liquidation_confirm", { password: $("#liq-pw").value, code: $("#liq-code").value, ...fields, ...sig });
    });
  });
  on("btn-real", async () => {
    const st = lastStatus || {};
    sheet(`<h2>Activation du mode réel</h2>
      <p class="bad"><b>Avertissement :</b> la rentabilité durable n'est pas démontrée. Les résultats passés ou simulés ne garantissent rien. Vous pouvez perdre la totalité du capital engagé.</p>
      <label class="chk"><input type="checkbox" id="r1"> La clé API Bitvavo n'a PAS le droit de retrait</label>
      <label class="chk"><input type="checkbox" id="r2"> La clé est restreinte à l'IP fixe du serveur</label>
      <label class="chk"><input type="checkbox" id="r3"> La 2FA est activée sur mon compte Bitvavo</label>
      <label class="chk"><input type="checkbox" id="r4"> J'accepte le risque de perte totale</label>
      <input id="r-pw" type="password" placeholder="Mot de passe" autocomplete="current-password">
      <input id="r-code" inputmode="numeric" autocomplete="one-time-code" placeholder="Code à 6 chiffres (si double authentification)">
      <input id="r-sp" type="password" placeholder="Phrase de signature (jamais envoyée)" autocomplete="off">
      <p class="mute">Recopiez exactement : <b>${esc(st.phrase_activation_reel)}</b></p><input id="r-cf" autocomplete="off">
      <button class="btn danger" id="r-go">Activer le réel</button>`);
    $("#r-go").onclick = () => run(async () => {
      const fields = { confirmation: $("#r-cf").value, declare_retrait_desactive: $("#r1").checked, declare_ip_fixe: $("#r2").checked, declare_2fa: $("#r3").checked, accepte_risque_perte_totale: $("#r4").checked };
      const sig = await signed("activate_real", fields, $("#r-sp").value, $("#r-pw").value);
      await cmd("/api/control/activate_real", { password: $("#r-pw").value, code: $("#r-code").value, ...fields, ...sig });
    });
  });
}

function showLogin(motif = "") {
  CACHE.clear(); generation++; dernierHtml = "";  // PATCH 12 : aucune donnée en mémoire après une déconnexion
  $("#tabs").hidden = true; $("#mode").innerHTML = ""; $("#mode").className = "mode";
  $("#view").innerHTML = `<div class="login"><span class="logo">${LOGO}</span><h1>Nelyqor</h1><div class="tagline">Trading crypto assisté par IA</div>
    ${motif ? `<p class="reason warn" id="login-motif">${esc(motif)}</p>` : ""}
    <div class="card">
    <input id="user" autocomplete="username" autocapitalize="none" spellcheck="false" placeholder="Identifiant">
    <input id="pw" type="password" placeholder="Mot de passe" autocomplete="current-password">
    <input id="code" inputmode="numeric" autocomplete="one-time-code" placeholder="Code à 6 chiffres (si activé)">
    <button class="btn primary" id="go">Se connecter</button><p id="err" class="bad"></p></div>
    <p class="mute"><a href="?demo=1" style="color:var(--accent)">Voir le mode démo (données fictives)</a></p></div>`;
  $("#go").onclick = async () => {
    try {
      const r = await fetch("/api/login", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ username: $("#user").value, password: $("#pw").value, code: $("#code").value }) });
      const b = await r.json(); if (!r.ok) throw new Error(b.error);
      csrf = b.csrf; sessionStorage.setItem("csrf", csrf); start();
    } catch (e) { $("#err").textContent = e.message; }
  };
}

function start() {
  $("#tabs").hidden = false;
  $("#fab-stop").onclick = () => askStop(cmd);  // PATCH 17 : relié dès le démarrage, même si la première page échoue
  document.querySelectorAll(".tabs [data-tab]").forEach((b) => { b.onclick = () => go(b.dataset.tab); });
  render();
  // PATCH 17 : rien en arrière-plan (iPhone verrouillé, autre application : batterie et données) ; le fond relit
  // les données PUIS met à jour en place (avant : affichage du cache avec « données d'il y a 30 s », puis 2e rendu)
  const visible = () => document.visibilityState !== "hidden";
  setInterval(() => { if (tab === "accueil" && visible() && !utilisateurOccupe()) render({ frais: true, fond: true }); }, 30000);
  setInterval(() => visible() && rafraichirPosition(false), 10000);  // PATCH 10 : cours en direct (léger)
  setInterval(() => visible() && rafraichirPosition(true), 60000);   // bougies : mise à jour sans réinitialiser zoom ni position
  setInterval(() => { if (tab === "reglages" && visible() && ui.majEnCours && !utilisateurOccupe()) render({ frais: true, fond: true }); }, 5000);  // progression
  let cacheDepuis = 0;  // retour au premier plan après plus de 20 s : l'écran affiché est relu tout de suite
  document.addEventListener("visibilitychange", () => {
    if (!visible()) { cacheDepuis = Date.now(); return; }
    if (cacheDepuis && Date.now() - cacheDepuis > 20000 && !utilisateurOccupe() && ["accueil", "marches", "ia", "strategies"].includes(tab)) render({ frais: true, fond: true });
    cacheDepuis = 0;
  });
}

if ("serviceWorker" in navigator) navigator.serviceWorker.register("sw.js").catch(() => {});
if (demo) start();
else demarrer(0);
// PATCH 14 — au lancement (notamment juste après une mise à jour), le serveur peut être en train de redémarrer : seule
// une réponse 401 (session absente ou expirée) affiche la connexion ; une panne passagère est réessayée automatiquement.
function demarrer(essai) {
  api("/api/session", { frais: true }).then((s) => { csrf = s.csrf; sessionStorage.setItem("csrf", csrf); start(); }).catch((e) => {
    if (e.message === "auth") return;  // showLogin() déjà affiché par api() (401)
    const d = Math.min(30, 2 ** Math.min(essai, 5));
    $("#view").innerHTML = `<div class="card" id="reconnexion"><h2>Serveur momentanément indisponible</h2><p>Le serveur redémarre peut-être (mise à jour en cours). Votre session est conservée : nouvelle tentative dans ${d} s…</p><p class="mute">${esc(e.message || "réseau")}</p></div>`;
    setTimeout(() => demarrer(essai + 1), d * 1000);
  });
}
