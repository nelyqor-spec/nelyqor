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

// ---------------------------------------------------------------- graphique en chandeliers
export function chandeliers(canvas, bougies, niveaux, opts = {}) {
  const ctx = canvas.getContext("2d");
  const css = getComputedStyle(document.documentElement);
  const C = { up: "#22c55e", down: "#ef4444", grid: "rgba(148,163,184,.12)", txt: "#94a3b8", blue: "#3b82f6",
    green: "#22c55e", red: "#ef4444", cur: "#34d399", stat: "#86efac" };
  const st = { n: Math.min(60, bougies.length), fin: bougies.length, cx: null };
  const AXE = 66;
  function dessiner() {
    const dpr = window.devicePixelRatio || 1, W = canvas.clientWidth, H = canvas.clientHeight;
    canvas.width = W * dpr; canvas.height = H * dpr; ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, W, H);
    const vis = bougies.slice(Math.max(0, st.fin - st.n), st.fin);
    if (!vis.length) return;
    const lv = niveaux.filter((l) => Number(l.prix) > 0);
    let lo = Math.min(...vis.map((b) => b[3]), ...lv.map((l) => l.prix)), hi = Math.max(...vis.map((b) => b[2]), ...lv.map((l) => l.prix));
    const pad = (hi - lo) * 0.06 || hi * 0.01; lo -= pad; hi += pad;
    const pw = W - AXE, ph = H - 22, TOP = 10, Y = (p) => TOP + (ph - TOP) - ((p - lo) / (hi - lo)) * (ph - TOP), bw = pw / st.n;
    ctx.font = "11px -apple-system, system-ui, sans-serif"; ctx.textBaseline = "middle";
    for (let i = 0; i <= 5; i++) { // grille + axe des prix
      const p = lo + ((hi - lo) * i) / 5, y = Y(p);
      ctx.strokeStyle = C.grid; ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(pw, y); ctx.stroke();
      ctx.fillStyle = C.txt; ctx.fillText(opts.fmt(p), pw + 6, y);
    }
    const ent = lv.find((l) => l.type === "entree"), cible = lv.find((l) => l.type === "tp" || l.type === "stat"), sl = lv.find((l) => l.type === "stop");
    if (ent && cible) { ctx.fillStyle = "rgba(34,197,94,.10)"; ctx.fillRect(0, Y(Math.max(ent.prix, cible.prix)), pw, Math.abs(Y(ent.prix) - Y(cible.prix))); }
    if (ent && sl) { ctx.fillStyle = "rgba(239,68,68,.10)"; ctx.fillRect(0, Y(ent.prix), pw, Math.abs(Y(sl.prix) - Y(ent.prix))); }
    vis.forEach((b, i) => {
      const x = i * bw + bw / 2, up = b[4] >= b[1];
      ctx.strokeStyle = ctx.fillStyle = up ? C.up : C.down;
      ctx.beginPath(); ctx.moveTo(x, Y(b[2])); ctx.lineTo(x, Y(b[3])); ctx.stroke();
      const h = Math.max(1, Math.abs(Y(b[1]) - Y(b[4])));
      ctx.fillRect(x - Math.max(1, bw * 0.32), Math.min(Y(b[1]), Y(b[4])), Math.max(2, bw * 0.64), h);
    });
    for (const l of lv) { // niveaux : pointillés, étiquette à droite
      const y = Y(l.prix), col = { entree: C.blue, tp: C.green, stat: C.stat, stop: C.red, prix: C.cur }[l.type];
      ctx.strokeStyle = col; ctx.lineWidth = l.type === "prix" ? 1 : 1.4;
      ctx.setLineDash(l.type === "prix" ? [2, 3] : l.actif === false || l.type === "stat" ? [2, 4] : [6, 4]);
      ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(pw, y); ctx.stroke(); ctx.setLineDash([]); ctx.lineWidth = 1;
      const t = `${l.label} ${opts.fmt(l.prix)}`, tw = ctx.measureText(t).width + 10;
      const xl = l.type === "prix" ? pw : Math.max(0, pw - tw - 4);
      ctx.fillStyle = col; ctx.globalAlpha = l.type === "prix" ? 1 : 0.9;
      ctx.fillRect(xl, y - 9, l.type === "prix" ? AXE : tw, 18); ctx.globalAlpha = 1;
      ctx.fillStyle = l.type === "prix" || l.type === "stat" ? "#04121a" : "#fff";
      ctx.fillText(l.type === "prix" ? opts.fmt(l.prix) : t, xl + 5, y);
    }
    ctx.fillStyle = C.txt; // axe du temps : 4 repères
    for (let k = 0; k < 4; k++) {
      const i = Math.floor(((k + 0.5) * vis.length) / 4), b = vis[i];
      if (b) ctx.fillText(opts.heure(b[0]), i * bw, H - 8);
    }
    if (st.cx !== null) { // lecture tactile
      const i = Math.max(0, Math.min(vis.length - 1, Math.floor(st.cx / bw))), b = vis[i], x = i * bw + bw / 2;
      ctx.strokeStyle = C.txt; ctx.setLineDash([3, 3]); ctx.beginPath(); ctx.moveTo(x, 0); ctx.lineTo(x, ph); ctx.stroke(); ctx.setLineDash([]);
      opts.lecture && opts.lecture(b);
    }
  }
  // zoom (pincement / molette), déplacement (glisser), lecture (toucher)
  const pts = new Map(); let d0 = null, n0 = st.n, x0 = null, fin0 = st.fin;
  const bw = () => (canvas.clientWidth - AXE) / st.n;
  canvas.style.touchAction = "none";
  canvas.onpointerdown = (e) => { canvas.setPointerCapture(e.pointerId); pts.set(e.pointerId, e.clientX); x0 = e.clientX; fin0 = st.fin; st.cx = e.offsetX; dessiner(); };
  canvas.onpointermove = (e) => {
    if (!pts.has(e.pointerId)) return;
    pts.set(e.pointerId, e.clientX);
    if (pts.size === 2) {
      const [a, b] = [...pts.values()], d = Math.abs(a - b);
      if (d0 === null) { d0 = d; n0 = st.n; }
      st.n = Math.max(15, Math.min(bougies.length, Math.round((n0 * d0) / Math.max(20, d)))); st.cx = null;
    } else if (Math.abs(e.clientX - x0) > 12) {
      st.fin = Math.max(st.n, Math.min(bougies.length, Math.round(fin0 - (e.clientX - x0) / bw()))); st.cx = null;
    } else st.cx = e.offsetX;
    dessiner();
  };
  canvas.onpointerup = canvas.onpointercancel = (e) => { pts.delete(e.pointerId); if (pts.size < 2) d0 = null; };
  canvas.onwheel = (e) => { e.preventDefault(); st.n = Math.max(15, Math.min(bougies.length, Math.round(st.n * (e.deltaY > 0 ? 1.15 : 0.87)))); dessiner(); };
  dessiner();
  return { dessiner };
}

export const nomStrategie = (s) => (s ? String(s).replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase()) : "—");
