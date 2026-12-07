// PATCH 9 — fiche détaillée d'une position : chandeliers interactifs (canvas, sans bibliothèque), niveaux, scénarios,
// raisonnement ENREGISTRÉ par le moteur, historique. Aucune donnée inventée : une information absente est dite absente.

export const UNITES = [["1m", "1 min"], ["5m", "5 min"], ["15m", "15 min"], ["1h", "1 h"], ["4h", "4 h"], ["1d", "1 j"]];

// Nombre de décimales adapté au prix (jamais 0,00 € pour un prix positif) : 4 chiffres significatifs au moins.
export function decimales(v) {
  const x = Math.abs(Number(v));
  if (!Number.isFinite(x) || x === 0) return 2;
  if (x >= 1000) return 2;
  if (x >= 1) return 4;
  return Math.min(10, Math.max(4, 5 - Math.floor(Math.log10(x))));  // 6 chiffres significatifs
}
export function prixFmt(v) {
  if (v === null || v === undefined || v === "" || !Number.isFinite(Number(v))) return "—";
  const d = decimales(v);
  return Number(v).toLocaleString("fr-FR", { minimumFractionDigits: 2, maximumFractionDigits: d }) + " €";
}

// Scénarios APRÈS FRAIS de vente (les frais d'achat sont déjà dans le coût). Objectif : ordre take-profit actif s'il
// existe, sinon objectif STATISTIQUE (issues passées), signalé comme tel ; aucun objectif inventé.
export function scenarios({ qte, cout, frais, stop, stopActif, tp, objectif }) {
  const q = Number(qte), c = Number(cout), f = Number(frais) || 0;
  if (!(q > 0) || !(c > 0)) return null;
  const val = (p) => q * Number(p) * (1 - f) - c;
  const cible = tp ? Number(tp) : objectif ? Number(objectif) : null;
  const fav = cible ? { prix: cible, eur: val(cible), pct: val(cible) / c, type: tp ? "ordre" : "statistique" } : null;
  const def = Number(stop) > 0 ? { prix: Number(stop), eur: val(stop), pct: val(stop) / c, actif: !!stopActif } : null;
  const ratio = fav && def && def.eur < 0 && fav.eur > 0 ? fav.eur / -def.eur : null;
  return { fav, def, ratio };
}

// PATCH 19 — prix de l'objectif statistique enregistré à l'achat (formule 2 : déjà corrigée ; avant : correction du coût
// aller-retour enregistré à l'achat ; sans ce coût enregistré, la valeur est affichée telle quelle)
export function objectifPrix(od) {
  const o = (od || {}).objectifs;
  if (!o || !Number(o.prix_favorable)) return null;
  if (o.formule === 2) return Number(o.prix_favorable);
  const rt = Number(od.cout_aller_retour);
  return Number(o.prix_favorable) * (Number.isFinite(rt) && rt > 0 ? 1 + rt : 1);
}

// ---------------------------------------------------------------- graphique en chandeliers (PATCH 10)
export const DUREES = { "1m": 6e4, "5m": 3e5, "15m": 9e5, "1h": 36e5, "4h": 144e5, "1d": 864e5 };

// Pas « rond » (1, 2, 2,5, 5 × 10^k) pour une grille lisible
export function pasRond(x) {
  const e = Math.pow(10, Math.floor(Math.log10(x))), f = x / e;
  return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 2.5 ? 2.5 : f <= 5 ? 5 : 10) * e;
}
// Graduations de prix et nombre de décimales SUFFISANT pour distinguer deux graduations (faibles valeurs comprises)
export function graduationsPrix(lo, hi, n = 5) {
  let pas = pasRond((hi - lo) / n), out = [];
  const remplir = () => { out = []; for (let p = Math.ceil(lo / pas) * pas; p <= hi + pas * 1e-9; p += pas) out.push(+p.toPrecision(12)); };
  remplir();
  while (out.length < 4 && pas > 0) { pas = pasRond(pas / 2.01); remplir(); }  // au moins 4 graduations lisibles
  const dec = Math.min(10, Math.max(2, -Math.floor(Math.log10(pas)) + (pas / Math.pow(10, Math.floor(Math.log10(pas))) === 2.5 ? 1 : 0)));
  return { pas, ticks: out, dec };
}
// Repères de temps à l'HEURE LOCALE de l'appareil, alignés sur des multiples ronds selon l'étendue affichée
const PAS_T = [6e4, 3e5, 9e5, 18e5, 36e5, 72e5, 108e5, 216e5, 432e5, 864e5, 1728e5, 6048e5, 12096e5, 2592e6];
export function graduationsTemps(t0, t1, maxN) {
  const pas = PAS_T.find((x) => (t1 - t0) / x <= maxN) || PAS_T[PAS_T.length - 1];
  const tz = new Date(t0).getTimezoneOffset() * 6e4, out = [];
  if (pas >= 2592e6) { // mensuel : 1er du mois
    const d = new Date(t0); d.setDate(1); d.setHours(0, 0, 0, 0);
    for (d.setMonth(d.getMonth() + 1); d.getTime() <= t1; d.setMonth(d.getMonth() + 1)) out.push(d.getTime());
  } else {
    for (let t = Math.ceil((t0 - tz) / pas) * pas + tz; t <= t1; t += pas) out.push(t);
  }
  return { pas, ticks: out };
}
export function libelleTemps(t, pas) {
  const d = new Date(t), j = (x) => x.toLocaleDateString("fr-FR", { day: "2-digit", month: "2-digit" });
  if (pas >= 864e5) return j(d);
  // minuit : la date seule ; sinon l'heure locale
  if (d.getHours() === 0 && d.getMinutes() === 0) return j(d);
  return d.toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" });
}
// Bougies triées par horodatage CROISSANT, une seule par horodatage (la dernière reçue) : la plus récente à droite
export function preparerBougies(bg) {
  const m = new Map();
  for (const b of bg || []) if (Array.isArray(b) && Number.isFinite(Number(b[0]))) m.set(Number(b[0]), b.map(Number));
  return [...m.keys()].sort((a, b) => a - b).map((t) => m.get(t));
}
// Périodes d'affichage, indépendantes de l'unité des chandeliers ; réglage par défaut cohérent par unité
export const PERIODES_G = [["1h", "1 h", 36e5], ["6h", "6 h", 216e5], ["24h", "24 h", 864e5], ["7j", "7 j", 6048e5],
  ["30j", "30 j", 2592e6], ["90j", "90 j", 7776e6]];
export const PERIODE_DEFAUT = { "1m": "1h", "5m": "6h", "15m": "24h", "1h": "7j", "4h": "30j", "1d": "90j" };
// une période n'est proposée que si elle donne entre 6 et 300 chandeliers dans l'unité choisie
export function periodePossible(per, unite) {
  const p = PERIODES_G.find((x) => x[0] === per), n = p ? p[2] / DUREES[unite] : 0;
  return n >= 6 && n <= 300;
}
export function nbBougies(per, unite) {
  const p = PERIODES_G.find((x) => x[0] === per);
  return p ? Math.round(p[2] / DUREES[unite]) : 60;
}
// Bougie EN FORMATION mise à jour avec le dernier cours RÉEL (ticker) s'il tombe dans sa période ; jamais de bougie créée
export function fusionDirect(bg, unite, direct) {
  const bougies = preparerBougies(bg);
  if (!bougies.length || !direct || !(direct.prix > 0)) return bougies;
  const last = bougies[bougies.length - 1], dur = DUREES[unite];
  if (!(direct.ms >= last[0] && direct.ms < last[0] + dur)) return bougies;
  const b = [last[0], last[1], Math.max(last[2], direct.prix), Math.min(last[3], direct.prix), direct.prix, last[5]];
  return [...bougies.slice(0, -1), b];
}

export function chandeliers(canvas, bougies0, niveaux0, opts = {}) {
  const ctx = canvas.getContext("2d");
  const C = { up: "#22c55e", down: "#ef4444", grid: "rgba(148,163,184,.12)", txt: "#94a3b8", blue: "#3b82f6",
    green: "#22c55e", red: "#ef4444", cur: "#34d399", stat: "#86efac" };
  let bougies = preparerBougies(bougies0), niveaux = niveaux0;
  let lignes = opts.indicateurs ? opts.indicateurs(bougies) : [];
  const st = { n: Math.min(opts.n || 60, bougies.length), fin: opts.fin && opts.fin <= bougies.length ? opts.fin : bougies.length, cx: null };
  const FONT = "11px -apple-system, system-ui, sans-serif";
  let AXE = 60;
  function dessiner() {
    const dpr = window.devicePixelRatio || 1, W = canvas.clientWidth, H = canvas.clientHeight;
    canvas.width = W * dpr; canvas.height = H * dpr; ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, W, H);
    const vis = bougies.slice(Math.max(0, st.fin - st.n), st.fin);
    if (!vis.length) return;
    const lv = niveaux.filter((l) => Number(l.prix) > 0);
    let lo = Math.min(...vis.map((b) => b[3]), ...lv.map((l) => l.prix)), hi = Math.max(...vis.map((b) => b[2]), ...lv.map((l) => l.prix));
    const pad = (hi - lo) * 0.06 || hi * 0.01; lo -= pad; hi += pad;
    ctx.font = FONT; ctx.textBaseline = "middle";
    const gp = graduationsPrix(lo, hi, Math.max(3, Math.floor((H - 34) / 52))), fmt = (p, d = gp.dec) => Number(p).toLocaleString("fr-FR", { minimumFractionDigits: Math.min(d, gp.dec), maximumFractionDigits: d });
    const cur = lv.find((l) => l.type === "prix");
    const decCur = Math.max(gp.dec, cur ? opts.dec(cur.prix) : 0);
    // largeur de l'axe MESURÉE : aucune valeur coupée, en plein écran comme en portrait
    AXE = Math.ceil(Math.max(44, ...gp.ticks.map((p) => ctx.measureText(fmt(p)).width), cur ? ctx.measureText(fmt(cur.prix, decCur)).width : 0)) + 14;
    // PATCH 15b : panneau des volumes (bas du graphique) si demandé ; les prix occupent le reste
    const pw = W - AXE, ph = H - 24, TOP = 10, volH = opts.volumes ? Math.round((ph - TOP) * 0.18) : 0, pb = ph - volH;
    const Y = (p) => TOP + (pb - TOP) - ((p - lo) / (hi - lo)) * (pb - TOP), bw = pw / st.n;
    const yCur = cur ? Y(cur.prix) : null;
    // étiquettes des niveaux : jamais superposées (écartées d'au moins 20 px), la ligne reste au vrai prix
    const pos = new Map(), tri = lv.slice().sort((a, b) => Y(a.prix) - Y(b.prix));
    tri.forEach((l, i) => { let y = Y(l.prix); if (i) y = Math.max(y, pos.get(tri[i - 1]) + 20); pos.set(l, Math.min(y, pb - 9)); });
    for (let i = tri.length - 2; i >= 0; i--) pos.set(tri[i], Math.min(pos.get(tri[i]), pos.get(tri[i + 1]) - 20));
    let yPrec = -1e9;
    for (const p of gp.ticks) { // grille + axe des prix ; pas de chevauchement avec l'étiquette du cours
      const y = Y(p);
      if (Math.abs(y - yPrec) < 22) continue;
      yPrec = y;
      ctx.strokeStyle = C.grid; ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(pw, y); ctx.stroke();
      if (y > 6 && y < pb - 2 && (yCur === null || Math.abs(y - (cur ? pos.get(cur) : yCur)) > 15)) { ctx.fillStyle = C.txt; ctx.fillText(fmt(p), pw + 7, y); }
    }
    const ent = lv.find((l) => l.type === "entree"), cible = lv.find((l) => l.type === "tp" || l.type === "stat"), sl = lv.find((l) => l.type === "stop");
    if (ent && cible) { ctx.fillStyle = "rgba(34,197,94,.10)"; ctx.fillRect(0, Y(Math.max(ent.prix, cible.prix)), pw, Math.abs(Y(ent.prix) - Y(cible.prix))); }
    if (ent && sl) { ctx.fillStyle = "rgba(239,68,68,.10)"; ctx.fillRect(0, Y(ent.prix), pw, Math.abs(Y(sl.prix) - Y(ent.prix))); }
    const dur = DUREES[opts.unite] || 36e5, maint = opts.maintenant ? opts.maintenant() : Date.now();
    const i0 = Math.max(0, st.fin - st.n);
    if (volH) { // volumes RÉELS de Bitvavo (devise de base), échelle propre à la fenêtre visible
      const vmax = Math.max(...vis.map((b) => Number(b[5]) || 0)) || 1;
      vis.forEach((b, i) => { const hv = ((Number(b[5]) || 0) / vmax) * (volH - 4), x = i * bw + bw / 2, w = Math.max(1, bw * 0.64);
        ctx.fillStyle = b[4] >= b[1] ? "rgba(34,197,94,.35)" : "rgba(239,68,68,.35)"; ctx.fillRect(x - w / 2, ph - hv, w, hv); });
      ctx.fillStyle = C.txt; ctx.fillText("Volume", 4, pb + 10);
    }
    if (lignes.length) { // indicateurs (moyennes mobiles) calculés sur TOUTES les bougies chargées, tracés sur la fenêtre
      ctx.save(); ctx.beginPath(); ctx.rect(0, TOP, pw, pb - TOP); ctx.clip();
      for (const l of lignes) {
        ctx.strokeStyle = l.couleur; ctx.lineWidth = 1.3; ctx.beginPath(); let on = false;
        vis.forEach((_, i) => { const v = l.v[i0 + i]; if (!Number.isFinite(v)) { on = false; return; }
          const x = i * bw + bw / 2, y = Y(v); if (on) ctx.lineTo(x, y); else { ctx.moveTo(x, y); on = true; } });
        ctx.stroke();
      }
      ctx.restore(); ctx.lineWidth = 1;
    }
    vis.forEach((b, i) => {
      const x = i * bw + bw / 2, up = b[4] >= b[1], enCours = b[0] + dur > maint;
      ctx.strokeStyle = ctx.fillStyle = up ? C.up : C.down;
      ctx.globalAlpha = enCours ? 0.75 : 1;
      ctx.beginPath(); ctx.moveTo(x, Y(b[2])); ctx.lineTo(x, Y(b[3])); ctx.stroke();
      const h = Math.max(1, Math.abs(Y(b[1]) - Y(b[4]))), w = Math.max(2, bw * 0.64), y0 = Math.min(Y(b[1]), Y(b[4]));
      if (enCours) { // bougie en formation : contour seul + repère « en cours »
        ctx.setLineDash([2, 2]); ctx.strokeRect(x - w / 2, y0, w, h); ctx.setLineDash([]);
      } else ctx.fillRect(x - w / 2, y0, w, h);
      ctx.globalAlpha = 1;
    });
    for (const l of lv) { // niveaux : pointillés, étiquette à droite
      const y = Y(l.prix), ye = Math.max(9, pos.get(l)), col = { entree: C.blue, tp: C.green, stat: C.stat, stop: C.red, prix: C.cur, support: "#38bdf8", resistance: "#f59e0b" }[l.type];
      ctx.strokeStyle = col; ctx.lineWidth = l.type === "prix" ? 1 : 1.4;
      ctx.setLineDash(l.type === "prix" ? [2, 3] : l.actif === false || l.type === "stat" || l.type === "support" || l.type === "resistance" ? [2, 4] : [6, 4]);
      ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(pw, y); ctx.stroke(); ctx.setLineDash([]); ctx.lineWidth = 1;
      const val = fmt(l.prix, Math.max(gp.dec, opts.dec(l.prix)));
      const t = l.type === "prix" ? val : `${l.label} ${val}`, tw = ctx.measureText(t).width + 10;
      const xl = l.type === "prix" ? pw + 1 : Math.max(0, pw - tw - 4);
      if (Math.abs(ye - y) > 1) { ctx.strokeStyle = col; ctx.beginPath(); ctx.moveTo(l.type === "prix" ? pw : xl + tw, y); ctx.lineTo(l.type === "prix" ? pw + 4 : xl + tw + 4, ye); ctx.stroke(); }
      ctx.fillStyle = col; ctx.globalAlpha = l.type === "prix" ? 1 : 0.9;
      ctx.fillRect(xl, ye - 9, l.type === "prix" ? AXE - 1 : tw, 18); ctx.globalAlpha = 1;
      ctx.fillStyle = l.type === "prix" || l.type === "stat" ? "#04121a" : "#fff";
      ctx.fillText(t, xl + 5, ye);
    }
    // axe du temps : repères ronds à l'heure locale, adaptés à l'unité et à l'étendue visible
    const t0 = vis[0][0], t1 = vis[vis.length - 1][0], X = (t) => ((t - t0) / dur) * bw + bw / 2;
    const gt = graduationsTemps(t0, t1 + dur, Math.max(3, Math.floor(pw / 58)));
    ctx.fillStyle = C.txt; ctx.textAlign = "center"; let lastX = -1e9;
    for (const t of gt.ticks) {
      const x = X(t); if (x < 18 || x > pw - 18) continue;
      const lab = libelleTemps(t, gt.pas), w = ctx.measureText(lab).width;
      if (x - w / 2 < lastX + 6) continue;
      ctx.strokeStyle = C.grid; ctx.beginPath(); ctx.moveTo(x, TOP); ctx.lineTo(x, ph); ctx.stroke();
      ctx.fillText(lab, x, H - 9); lastX = x + w / 2;
    }
    ctx.textAlign = "left";
    if (st.cx !== null) { // lecture tactile
      const i = Math.max(0, Math.min(vis.length - 1, Math.floor(st.cx / bw))), b = vis[i], x = i * bw + bw / 2;
      ctx.strokeStyle = C.txt; ctx.setLineDash([3, 3]); ctx.beginPath(); ctx.moveTo(x, 0); ctx.lineTo(x, ph); ctx.stroke(); ctx.setLineDash([]);
      opts.lecture && opts.lecture(b, b[0] + dur > maint);
    }
  }
  // zoom (pincement / molette), déplacement (glisser), lecture (toucher) ; animation par requestAnimationFrame
  const pts = new Map(); let d0 = null, n0 = st.n, x0 = null, fin0 = st.fin, rq = 0;
  const redessiner = () => { if (!rq) rq = requestAnimationFrame(() => { rq = 0; dessiner(); }); };
  const largeur = () => (canvas.clientWidth - AXE) / st.n;
  canvas.style.touchAction = "none";
  canvas.onpointerdown = (e) => { canvas.setPointerCapture(e.pointerId); pts.set(e.pointerId, e.clientX); x0 = e.clientX; fin0 = st.fin; st.cx = e.offsetX; redessiner(); };
  canvas.onpointermove = (e) => {
    if (!pts.has(e.pointerId)) return;
    pts.set(e.pointerId, e.clientX);
    if (pts.size === 2) {
      const [a, b] = [...pts.values()], d = Math.abs(a - b);
      if (d0 === null) { d0 = d; n0 = st.n; }
      st.n = Math.max(15, Math.min(bougies.length, Math.round((n0 * d0) / Math.max(20, d)))); st.fin = Math.max(st.n, st.fin); st.cx = null;
    } else if (Math.abs(e.clientX - x0) > 12) {
      st.fin = Math.max(st.n, Math.min(bougies.length, Math.round(fin0 - (e.clientX - x0) / largeur()))); st.cx = null;
    } else st.cx = e.offsetX;
    redessiner();
  };
  canvas.onpointerup = canvas.onpointercancel = (e) => { pts.delete(e.pointerId); if (pts.size < 2) d0 = null; opts.vue && opts.vue({ n: st.n, fin: st.fin, auBout: st.fin === bougies.length }); };
  canvas.onwheel = (e) => { e.preventDefault(); st.n = Math.max(15, Math.min(bougies.length, Math.round(st.n * (e.deltaY > 0 ? 1.15 : 0.87)))); st.fin = Math.max(st.n, st.fin); redessiner(); };
  dessiner();
  return {
    dessiner,
    // nouvelles données SANS réinitialiser le zoom ni la position (collé au présent si on y était)
    maj(nb, nn) {
      const auBout = st.fin === bougies.length;
      bougies = nb ? preparerBougies(nb) : bougies; niveaux = nn || niveaux;
      lignes = opts.indicateurs ? opts.indicateurs(bougies) : [];
      st.n = Math.min(st.n, bougies.length) || Math.min(60, bougies.length);
      st.fin = auBout ? bougies.length : Math.min(st.fin, bougies.length);
      redessiner();
    },
  };
}

// PATCH 15b — moyenne mobile exponentielle (NaN tant que la fenêtre n'est pas remplie : rien d'inventé)
export function mme(valeurs, n) {
  const k = 2 / (n + 1), out = new Array(valeurs.length).fill(NaN);
  let m = null, cpt = 0, somme = 0;
  valeurs.forEach((v, i) => {
    if (!Number.isFinite(v)) { m = null; cpt = 0; somme = 0; return; }
    if (m === null) { somme += v; cpt += 1; if (cpt === n) { m = somme / n; out[i] = m; } return; }
    m = v * k + m * (1 - k); out[i] = m;
  });
  return out;
}
// RSI 14 (Wilder) de la dernière bougie, null si historique insuffisant
export function rsiDernier(cl, n = 14) {
  if (cl.length <= n) return null;
  let g = 0, p = 0;
  for (let i = 1; i <= n; i++) { const d = cl[i] - cl[i - 1]; if (d > 0) g += d; else p -= d; }
  g /= n; p /= n;
  for (let i = n + 1; i < cl.length; i++) { const d = cl[i] - cl[i - 1]; g = (g * (n - 1) + Math.max(d, 0)) / n; p = (p * (n - 1) + Math.max(-d, 0)) / n; }
  return p === 0 ? 100 : 100 - 100 / (1 + g / p);
}

export const nomStrategie = (s) => (s ? String(s).replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase()) : "—");
