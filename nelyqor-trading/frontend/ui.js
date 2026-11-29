// Logique d'affichage PURE de la refonte (sans DOM, testable avec node) : marchés (recherche, filtres, favoris),
// tracés des graphiques, libellés des actualités. Aucun calcul financier ici : seulement de la présentation.

export const MAJORS_N = 10; // « Majors » = les 10 marchés au plus fort volume 24 h (règle affichée à l'écran)

export function baseOf(market) { return String(market || "").split("-")[0].toUpperCase(); }

// Filtre et tri des marchés : `filtre` = tous | majors | altcoins | favoris | eligibles ; `q` = recherche libre.
export function filterMarkets(rows, { filtre = "tous", q = "", favoris = [], noms = {} } = {}) {
  const all = (rows || []).slice().sort((a, b) => (Number(b.volume_24h_eur) || 0) - (Number(a.volume_24h_eur) || 0));
  const majors = new Set(all.slice(0, MAJORS_N).map((r) => r.market));
  const fav = new Set(favoris);
  const needle = String(q || "").trim().toLowerCase();
  return all.filter((r) => {
    const b = baseOf(r.market);
    if (needle && !(r.market.toLowerCase().includes(needle) || String(noms[b] || "").toLowerCase().includes(needle))) return false;
    if (filtre === "majors") return majors.has(r.market);
    if (filtre === "altcoins") return !majors.has(r.market);
    if (filtre === "favoris") return fav.has(r.market);
    if (filtre === "eligibles") return !!r.eligible;
    return true;
  }).sort((a, b) => (Number(!!b.eligible) - Number(!!a.eligible)) || ((Number(b.volume_24h_eur) || 0) - (Number(a.volume_24h_eur) || 0)));
}

export function toggleFavori(list, market) {
  const s = new Set(list || []);
  if (s.has(market)) s.delete(market); else s.add(market);
  return [...s].sort();
}

// Points d'une courbe dans une boîte w×h (marge verticale `pad`) ; null si moins de 2 valeurs exploitables.
export function linePoints(values, w, h, pad = 4) {
  const v = (values || []).map(Number).filter(Number.isFinite);
  if (v.length < 2) return null;
  const mn = Math.min(...v), mx = Math.max(...v), span = mx - mn || 1;
  const pts = v.map((y, i) => [Math.round((i / (v.length - 1)) * w * 10) / 10, Math.round((h - pad - ((y - mn) / span) * (h - 2 * pad)) * 10) / 10]);
  return { pts, min: mn, max: mx, up: v[v.length - 1] >= v[0] };
}

// Couleur stable d'une pastille (crypto sans logo) : jamais un faux logo, seulement les initiales.
export function badgeColor(sym) {
  let h = 0;
  for (const c of String(sym)) h = (h * 31 + c.charCodeAt(0)) % 360;
  return `hsl(${h} 55% 42%)`;
}

export function relTime(ms, now = Date.now()) {
  if (!Number.isFinite(Number(ms))) return "—";
  const d = Math.max(0, now - Number(ms));
  const m = Math.round(d / 60000);
  if (m < 1) return "à l'instant";
  if (m < 60) return `il y a ${m} min`;
  const h = Math.round(m / 60);
  if (h < 24) return `il y a ${h} h`;
  return `il y a ${Math.round(h / 24)} j`;
}

export const IMPACT = {
  haussier: ["Haussier", "good"], baissier: ["Baissier", "bad"], neutre: ["Neutre", "info"], indetermine: ["Indéterminé", ""],
  positif: ["Haussier", "good"], negatif: ["Baissier", "bad"], // flux d'une version précédente
};
export const IMPORTANCE = { elevee: ["Importance élevée", "warn"], moyenne: ["Importance moyenne", "info"], faible: ["Importance faible", ""] };

// Filtre des actualités : toutes | importantes | risques | mescryptos (cryptos détenues ou favorites)
export function filterNews(items, filtre = "toutes", mine = []) {
  const m = new Set((mine || []).map((x) => baseOf(x)));
  return (items || []).filter((n) => {
    if (filtre === "importantes") return n.importance === "elevee";
    if (filtre === "risques") return n.impact === "baissier" || n.impact === "negatif";
    if (filtre === "haussieres") return n.impact === "haussier" || n.impact === "positif";
    if (filtre === "mescryptos") return (n.cryptos || []).some((c) => m.has(String(c).toUpperCase()));
    return true;
  });
}

// Lien d'article : HTTPS uniquement (sinon aucun lien n'est proposé).
export function safeHttps(url) {
  try { const u = new URL(String(url)); return u.protocol === "https:" ? u.href : null; } catch (_) { return null; }
}

// PATCH 7 — géométrie de la courbe du capital (fonction pure, testée). Données RÉELLES uniquement : un point par
// instantané fourni par le serveur, aucun lissage ni point ajouté. Échelle proportionnée : l'écart vertical affiché
// couvre AU MOINS 2 % du capital (une perte de quelques centimes reste visuellement petite) et inclut toujours la
// ligne de référence (capital initial + apports). Abscisse = temps réel (un trou de données reste un trou).
export const PERIODES = [["24h", "24 h"], ["7j", "7 j"], ["30j", "30 j"], ["90j", "90 j"], ["tout", "Tout"]];
export function courbeGeom(points, marqueurs, w, h, pad = 8) {
  const p = (points || []).map((x) => ({ t: Number(x.t), v: Number(x.v), ref: Number(x.ref) }))
    .filter((x) => Number.isFinite(x.t) && Number.isFinite(x.v));
  if (p.length < 2) return null;
  const refs = p.map((x) => (Number.isFinite(x.ref) ? x.ref : p[0].v));
  let lo = Math.min(...p.map((x) => x.v), ...refs), hi = Math.max(...p.map((x) => x.v), ...refs);
  const minSpan = 0.02 * Math.max(Math.abs(refs[refs.length - 1]), Math.abs(p[p.length - 1].v), 1);
  if (hi - lo < minSpan) { const c = (hi + lo) / 2; lo = c - minSpan / 2; hi = c + minSpan / 2; }
  const t0 = p[0].t, t1 = p[p.length - 1].t, dt = t1 - t0 || 1;
  const X = (t) => Math.round(((t - t0) / dt) * w * 10) / 10;
  const Y = (v) => Math.round((h - pad - ((v - lo) / (hi - lo)) * (h - 2 * pad)) * 10) / 10;
  const pts = p.map((x) => [X(x.t), Y(x.v)]);
  const refPts = p.map((x, i) => [X(x.t), Y(refs[i])]);
  // performance de la période HORS apports : variation du capital moins variation de la référence
  const perf = (p[p.length - 1].v - p[0].v) - (refs[refs.length - 1] - refs[0]);
  const near = (t) => { let k = 0; for (let i = 1; i < p.length; i++) if (Math.abs(p[i].t - t) < Math.abs(p[k].t - t)) k = i; return k; };
  const marks = (marqueurs || []).map((m) => ({ ...m, t: Number(m.t) })).filter((m) => m.t >= t0 && m.t <= t1)
    .map((m) => ({ ...m, x: X(m.t), y: pts[near(m.t)][1] }));
  return { pts, refPts, marks, data: p, perf, up: perf >= 0, min: Math.min(...p.map((x) => x.v)),
           max: Math.max(...p.map((x) => x.v)), lo, hi, near };
}
