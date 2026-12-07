// PATCH 18 — courbe de prix (inspirée des pages de marché type CoinMarketCap), canvas sans bibliothèque.
// - vert au-dessus du prix de DÉBUT de période (ligne pointillée), rouge en dessous ; dégradé léger sous la courbe ;
// - échelle des prix à droite, heures / dates en bas ; lecture au doigt (prix exact et heure du point réel) ;
// - taille fixée par la MISE EN PAGE (largeur du conteneur, hauteur CSS), jamais par les pixels du canvas : avant,
//   la largeur interne (× densité d'écran) devenait la largeur affichée et grossissait à chaque dessin ;
// - aucun mouvement inventé : tracé en ESCALIER pour les transactions (prix constant jusqu'à la suivante), segments
//   entre clôtures réelles pour les bougies ; le dernier prix reçu prolonge la courbe jusqu'à son heure de réception.

export const PERIODES_COURBE = [["1m", "1 min"], ["5m", "5 min"], ["15m", "15 min"], ["1h", "1 h"], ["4h", "4 h"],
  ["24h", "24 h"], ["7j", "7 j"], ["30j", "30 j"], ["90j", "90 j"], ["1a", "1 an"], ["tout", "Tout"]];
export const DUREE_PERIODE = { "1m": 6e4, "5m": 3e5, "15m": 9e5, "1h": 36e5, "4h": 144e5, "24h": 864e5,
  "7j": 6048e5, "30j": 2592e6, "90j": 7776e6, "1a": 31536e6, tout: null };

// --- fusion des données reçues en direct (fonctions pures, testées)
// transactions : ajoutées dans l'ordre, jamais avant le dernier point (aucun recul dans le temps)
export function fusionTransactions(pts, tx) {
  const out = pts.slice();
  for (const x of tx || []) {
    const t = Number(x[0]), v = Number(x[1]), d = out[out.length - 1];
    if (!(v > 0) || !Number.isFinite(t)) continue;
    if (d && (t < d[0] || (t === d[0] && v === d[1]))) continue;
    out.push([t, v]);
  }
  return out;
}
// bougies CLÔTURÉES (début + pas ≤ maintenant) : un point = clôture à l'heure de clôture ; la bougie en formation
// n'ajoute aucun point (le dernier prix échangé sert de prolongement)
export function fusionBougies(pts, bougies, pas, maintenant) {
  let out = pts.slice();
  for (const b of bougies || []) {
    const t = Number(b[0]) + pas, v = Number(b[4]);
    if (t > maintenant || !(v > 0)) continue;
    const i = out.findIndex((p) => p[0] >= t);
    if (i < 0) out.push([t, v]);
    else if (out[i][0] === t) out[i] = [t, v];
    else out = [...out.slice(0, i), [t, v], ...out.slice(i)];
  }
  return out;
}
// fenêtre glissante : prix au début de la période (dernier point connu à cet instant), puis les points suivants
export function fenetre(pts, debut, fin = Infinity) {
  let base = null;
  const dans = [];
  for (const p of pts) { if (p[0] <= debut) base = p; else if (p[0] <= fin) dans.push(p); }
  return base ? [[debut, base[1]], ...dans] : dans;
}

const PAS_T = [1e3, 2e3, 5e3, 1e4, 15e3, 3e4, 6e4, 12e4, 3e5, 6e5, 9e5, 18e5, 36e5, 72e5, 108e5, 144e5, 216e5,
  432e5, 864e5, 1728e5, 3456e5, 6048e5, 12096e5];
function graduationsTemps(t0, t1, n) {
  const tz = new Date(t0).getTimezoneOffset() * 6e4, out = [];
  const pas = PAS_T.find((x) => (t1 - t0) / x <= n);
  if (!pas) { // mois / années : premier jour du mois
    const mois = Math.max(1, Math.ceil((t1 - t0) / 2592e6 / n));
    const m = [1, 2, 3, 6, 12, 24, 36].find((x) => x >= mois) || 12;
    const d = new Date(t0); d.setDate(1); d.setHours(0, 0, 0, 0);
    d.setMonth(Math.ceil((d.getMonth() + 1) / m) * m);
    for (; d.getTime() <= t1; d.setMonth(d.getMonth() + m)) out.push(d.getTime());
    return { pas: m * 2592e6, ticks: out };
  }
  for (let t = Math.ceil((t0 - tz) / pas) * pas + tz; t <= t1; t += pas) out.push(t);
  return { pas, ticks: out };
}
function libelleTemps(t, pas, etendue) {
  const d = new Date(t);
  if (pas >= 2592e6) return etendue > 4 * 31536e6 ? String(d.getFullYear()) : d.toLocaleDateString("fr-FR", { month: "short", year: "2-digit" });
  if (pas >= 864e5) return d.toLocaleDateString("fr-FR", { day: "numeric", month: "short" });
  if (pas < 6e4) return d.toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  if (d.getHours() === 0 && d.getMinutes() === 0 && etendue > 864e5) return d.toLocaleDateString("fr-FR", { day: "numeric", month: "short" });
  return d.toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" });
}
function pasRond(x) {
  const e = Math.pow(10, Math.floor(Math.log10(x))), f = x / e;
  return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 2.5 ? 2.5 : f <= 5 ? 5 : 10) * e;
}
// libellé compact de l'axe (assez de décimales pour distinguer deux graduations)
function fmtAxe(v, pas) {
  const dec = Math.min(10, Math.max(0, -Math.floor(Math.log10(pas)) + (pas / Math.pow(10, Math.floor(Math.log10(pas))) === 2.5 ? 1 : 0)));
  if (Math.abs(v) >= 1e6 && pas >= 1e4) return (v / 1e6).toLocaleString("fr-FR", { maximumFractionDigits: 3 }) + " M";
  if (Math.abs(v) >= 1e4 && pas >= 100) return (v / 1e3).toLocaleString("fr-FR", { maximumFractionDigits: 2 }) + " k";
  return v.toLocaleString("fr-FR", { minimumFractionDigits: Math.min(dec, 2), maximumFractionDigits: dec });
}
function couleur(nom, defaut) {
  const v = getComputedStyle(document.documentElement).getPropertyValue(nom).trim();
  return v || defaut;
}
function rgba(hex, a) {
  const h = hex.replace("#", "");
  if (h.length !== 6) return hex;
  return `rgba(${parseInt(h.slice(0, 2), 16)},${parseInt(h.slice(2, 4), 16)},${parseInt(h.slice(4, 6), 16)},${a})`;
}

// data : { points: [[t, prix]…], queue: [t, prix] | null, debut, fin, trace: "escalier" | "ligne", niveaux: [{prix, libelle, couleur}] }
// opts : { lecture(point | null), prixFmt(v), heureFmt(t) }
export function courbe(canvas, data0, opts = {}) {
  const ctx = canvas.getContext("2d");
  let data = data0, survol = null, rq = 0, W = 0, H = 0;
  const FONT = "11px -apple-system, system-ui, sans-serif";
  const etat = { geo: null };

  function mesurer() {
    // taille AFFICHÉE = celle du conteneur (largeur) et la hauteur CSS ; le canvas ne peut jamais l'élargir
    const r = canvas.getBoundingClientRect();
    W = Math.max(1, Math.round(r.width)); H = Math.max(1, Math.round(r.height));
    const dpr = Math.min(3, window.devicePixelRatio || 1), w = Math.round(W * dpr), h = Math.round(H * dpr);
    if (canvas.width !== w || canvas.height !== h) { canvas.width = w; canvas.height = h; }
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  }

  function serie() {
    const pts = data.points || [];
    const q = data.queue;
    const out = q && pts.length && q[0] > pts[pts.length - 1][0] ? [...pts, q] : pts.slice();
    return out;
  }

  function dessiner() {
    mesurer();
    ctx.clearRect(0, 0, W, H);
    const pts = serie();
    if (pts.length < 1 || W < 40) return;
    const C = { up: couleur("--good", "#16c784"), down: couleur("--bad", "#ea3943"), txt: couleur("--mute", "#94a3b8"),
      grid: rgba(couleur("--mute", "#94a3b8").startsWith("#") ? couleur("--mute", "#94a3b8") : "#94a3b8", 0.14),
      fond: couleur("--card", "#0b1830"), texte: couleur("--text", "#eaf3ff") };
    const base = pts[0][1];
    const niveaux = (data.niveaux || []).filter((l) => Number(l.prix) > 0);
    let lo = Math.min(...pts.map((p) => p[1]), base), hi = Math.max(...pts.map((p) => p[1]), base);
    for (const l of niveaux) { lo = Math.min(lo, l.prix); hi = Math.max(hi, l.prix); }
    const pad = (hi - lo) * 0.08 || Math.abs(hi) * 0.002 || 1; lo -= pad; hi += pad;
    ctx.font = FONT; ctx.textBaseline = "middle";
    const TOP = 10, BAS = 22;
    const ph = H - TOP - BAS;
    const nY = Math.max(3, Math.min(6, Math.floor(ph / 48)));
    let pas = pasRond((hi - lo) / nY); const ticks = [];
    for (let p = Math.ceil(lo / pas) * pas; p <= hi + pas * 1e-9; p += pas) ticks.push(+p.toPrecision(12));
    if (ticks.length < 3) { pas = pasRond(pas / 2.01); ticks.length = 0; for (let p = Math.ceil(lo / pas) * pas; p <= hi; p += pas) ticks.push(+p.toPrecision(12)); }
    const AXE = Math.ceil(Math.max(36, ...ticks.map((p) => ctx.measureText(fmtAxe(p, pas)).width))) + 10;
    const pw = W - AXE;
    const t0 = data.debut || pts[0][0];
    const t1 = Math.max(data.fin || 0, pts[pts.length - 1][0], t0 + 1);
    const X = (t) => ((t - t0) / (t1 - t0)) * (pw - 4);
    const Y = (v) => TOP + ph - ((v - lo) / (hi - lo)) * ph;
    etat.geo = { X, Y, pw, t0, t1, pts };
    // grille horizontale + échelle des prix à droite
    ctx.textAlign = "left";
    for (const p of ticks) {
      const y = Y(p); if (y < TOP - 1 || y > TOP + ph + 1) continue;
      ctx.strokeStyle = C.grid; ctx.lineWidth = 1; ctx.beginPath(); ctx.moveTo(0, Math.round(y) + 0.5); ctx.lineTo(pw, Math.round(y) + 0.5); ctx.stroke();
      ctx.fillStyle = C.txt; ctx.fillText(fmtAxe(p, pas), pw + 6, y);
    }
    // heures / dates en bas
    const gt = graduationsTemps(t0, t1, Math.max(2, Math.floor(pw / 70)));
    ctx.textAlign = "center"; let finPrec = -1e9;
    for (const t of gt.ticks) {
      const x = X(t), lab = libelleTemps(t, gt.pas, t1 - t0), w = ctx.measureText(lab).width;
      if (x - w / 2 < 2 || x + w / 2 > pw - 2 || x - w / 2 < finPrec + 8) continue;
      ctx.fillStyle = C.txt; ctx.fillText(lab, x, H - 9); finPrec = x + w / 2;
    }
    ctx.textAlign = "left";
    // chemin de la courbe (escalier pour les transactions)
    const yb = Y(base), esc = data.trace === "escalier";
    const chemin = () => {
      ctx.beginPath();
      pts.forEach((p, i) => {
        const x = X(p[0]), y = Y(p[1]);
        if (!i) ctx.moveTo(x, y);
        else { if (esc) ctx.lineTo(x, Y(pts[i - 1][1])); ctx.lineTo(x, y); }
      });
    };
    // escalier + flux des transactions actif : aucune transaction depuis la dernière -> le prix n'a pas changé,
    // le palier est prolongé jusqu'à maintenant (c'est le dernier prix échangé, rien n'est inventé)
    if (esc && data.prolonger && pts[pts.length - 1][0] < t1) pts.push([t1, pts[pts.length - 1][1]]);
    const xFin = X(pts[pts.length - 1][0]), xDeb = X(pts[0][0]);
    for (const [haut, col] of [[true, C.up], [false, C.down]]) {
      ctx.save();
      ctx.beginPath();
      if (haut) ctx.rect(0, 0, pw, yb); else ctx.rect(0, yb, pw, H);
      ctx.clip();
      // dégradé léger entre la courbe et la référence
      chemin(); ctx.lineTo(xFin, yb); ctx.lineTo(xDeb, yb); ctx.closePath();
      const g = ctx.createLinearGradient(0, haut ? TOP : yb, 0, haut ? yb : TOP + ph);
      g.addColorStop(haut ? 0 : 1, rgba(col, 0.28)); g.addColorStop(haut ? 1 : 0, rgba(col, 0.02));
      ctx.fillStyle = g; ctx.fill();
      chemin(); ctx.strokeStyle = col; ctx.lineWidth = 2; ctx.lineJoin = "round"; ctx.stroke();
      ctx.restore();
    }
    // référence : prix au début de la période (pointillés + étiquette à gauche)
    ctx.strokeStyle = C.txt; ctx.globalAlpha = 0.7; ctx.setLineDash([2, 3]); ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(0, yb); ctx.lineTo(pw, yb); ctx.stroke(); ctx.setLineDash([]); ctx.globalAlpha = 1;
    const lb = (opts.prixFmt ? opts.prixFmt(base) : String(base)).replace(" €", ""), lw = ctx.measureText(lb).width + 12;
    const yl = Math.min(TOP + ph - 9, Math.max(TOP + 9, yb));
    ctx.fillStyle = rgba(C.txt.startsWith("#") ? C.txt : "#94a3b8", 0.22); rond(ctx, 4, yl - 9, lw, 18, 9); ctx.fill();
    ctx.fillStyle = C.texte; ctx.fillText(lb, 10, yl);
    // niveaux de la position (entrée, stop, objectif) : tirets + étiquette à gauche
    // étiquettes jamais superposées (écartées d'au moins 18 px) ; la ligne reste au VRAI prix
    const tri = niveaux.slice().sort((a, b) => Y(a.prix) - Y(b.prix)), pos = new Map();
    placerEtiquettes(tri.map((l) => Y(l.prix)), TOP + 8, TOP + ph - 8, 18).forEach((y, i) => pos.set(tri[i], y));
    for (const l of tri) {
      const y = Y(l.prix), ye = pos.get(l); ctx.strokeStyle = l.couleur || C.txt; ctx.setLineDash([6, 4]); ctx.lineWidth = 1.2;
      ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(pw, y); ctx.stroke(); ctx.setLineDash([]);
      const t = l.libelle || "", tw = ctx.measureText(t).width + 10;
      ctx.fillStyle = l.couleur || C.txt; rond(ctx, pw - tw - 4, ye - 8, tw, 16, 4); ctx.fill();
      ctx.fillStyle = "#fff"; ctx.fillText(t, pw - tw + 1, ye);
    }
    // PATCH 23 — marqueurs des exécutions réelles du portefeuille : triangle vert sous le prix (achat), rouge au-dessus
    // (vente), au prix et à l'heure EXACTS de l'exécution ; seuls ceux de la période affichée sont dessinés
    for (const m of data.marqueurs || []) {
      if (!(m.t >= t0 && m.t <= t1) || !(m.prix > 0)) continue;
      const x = X(m.t), y = Y(m.prix), achat = m.sens === "achat", d = achat ? 1 : -1;
      ctx.fillStyle = achat ? C.up : C.down; ctx.strokeStyle = C.fond; ctx.lineWidth = 1.5;
      ctx.beginPath(); ctx.moveTo(x, y + d * 3); ctx.lineTo(x - 6, y + d * 13); ctx.lineTo(x + 6, y + d * 13); ctx.closePath(); ctx.fill(); ctx.stroke();
    }
    // dernier point : pastille et prix courant sur l'échelle
    const der = pts[pts.length - 1], colD = der[1] >= base ? C.up : C.down, yd = Y(der[1]);
    ctx.fillStyle = colD; ctx.beginPath(); ctx.arc(xFin, yd, 3.5, 0, 7); ctx.fill();
    ctx.fillStyle = rgba(colD, 0.25); ctx.beginPath(); ctx.arc(xFin, yd, 7, 0, 7); ctx.fill();
    const lp = fmtAxe(der[1], pas / 10);
    ctx.fillStyle = colD; rond(ctx, pw + 2, yd - 9, AXE - 3, 18, 4); ctx.fill();
    ctx.fillStyle = "#fff"; ctx.fillText(lp, pw + 5, yd);
    // lecture au doigt : point RÉEL le plus proche (jamais une valeur interpolée)
    if (survol) {
      const p = survol, x = X(p[0]), y = Y(p[1]);
      ctx.strokeStyle = C.txt; ctx.setLineDash([3, 3]); ctx.lineWidth = 1;
      ctx.beginPath(); ctx.moveTo(x, TOP); ctx.lineTo(x, TOP + ph); ctx.stroke();
      ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(pw, y); ctx.stroke(); ctx.setLineDash([]);
      ctx.fillStyle = C.fond; ctx.strokeStyle = p[1] >= base ? C.up : C.down; ctx.lineWidth = 2;
      ctx.beginPath(); ctx.arc(x, y, 5, 0, 7); ctx.fill(); ctx.stroke();
      const l1 = opts.prixFmt ? opts.prixFmt(p[1]) : String(p[1]), l2 = opts.heureFmt ? opts.heureFmt(p[0]) : new Date(p[0]).toLocaleString("fr-FR");
      ctx.font = "600 12px -apple-system, system-ui, sans-serif"; const w1 = ctx.measureText(l1).width;
      ctx.font = FONT; const w2 = ctx.measureText(l2).width, bw = Math.max(w1, w2) + 16;
      const bx = Math.min(pw - bw - 2, Math.max(2, x - bw / 2)), by = y - 52 < TOP ? y + 12 : y - 52;
      ctx.fillStyle = C.fond; ctx.strokeStyle = C.grid; ctx.lineWidth = 1; rond(ctx, bx, by, bw, 40, 8); ctx.fill(); ctx.stroke();
      ctx.fillStyle = C.texte; ctx.font = "600 12px -apple-system, system-ui, sans-serif"; ctx.fillText(l1, bx + 8, by + 13);
      ctx.font = FONT; ctx.fillStyle = C.txt; ctx.fillText(l2, bx + 8, by + 29);
    }
  }
  function rond(c, x, y, w, h, r) {
    c.beginPath(); c.moveTo(x + r, y); c.arcTo(x + w, y, x + w, y + h, r); c.arcTo(x + w, y + h, x, y + h, r);
    c.arcTo(x, y + h, x, y, r); c.arcTo(x, y, x + w, y, r); c.closePath();
  }
  const redessiner = () => { if (!rq) rq = requestAnimationFrame(() => { rq = 0; dessiner(); }); };
  // point réel le plus proche de l'abscisse touchée (recherche dichotomique)
  function pointA(xc) {
    const g = etat.geo; if (!g || !g.pts.length) return null;
    const t = g.t0 + (xc / (g.pw - 4)) * (g.t1 - g.t0), a = g.pts;
    let lo = 0, hi = a.length - 1;
    while (hi - lo > 1) { const m = (lo + hi) >> 1; if (a[m][0] <= t) lo = m; else hi = m; }
    if (data.trace === "escalier") return a[t >= a[hi][0] ? hi : lo];   // escalier : la dernière transaction avant
    return Math.abs(a[lo][0] - t) <= Math.abs(a[hi][0] - t) ? a[lo] : a[hi];
  }
  const lire = (e) => {
    const r = canvas.getBoundingClientRect(), x = e.clientX - r.left;
    if (etat.geo && x > etat.geo.pw) { survol = null; } else survol = pointA(Math.max(0, x));
    opts.lecture && opts.lecture(survol);
    redessiner();
  };
  const fin = () => { survol = null; opts.lecture && opts.lecture(null); redessiner(); };
  canvas.style.touchAction = "pan-y";   // défilement vertical de la page conservé, glissé horizontal = lecture
  canvas.onpointerdown = (e) => { try { canvas.setPointerCapture(e.pointerId); } catch (_) { /* déjà capturé */ } lire(e); };
  canvas.onpointermove = (e) => { if (e.pointerType === "mouse" || survol) lire(e); };
  canvas.onpointerup = canvas.onpointercancel = (e) => { if (e.pointerType !== "mouse") fin(); };
  canvas.onpointerleave = (e) => { if (e.pointerType === "mouse") fin(); };
  // redimensionnement (rotation, plein écran, clavier) : redessin à la nouvelle taille du CONTENEUR
  let ro = null;
  if (typeof ResizeObserver !== "undefined") { ro = new ResizeObserver(() => redessiner()); ro.observe(canvas.parentElement || canvas); }
  dessiner();
  return {
    dessiner: redessiner,
    maj(d) { data = { ...data, ...d }; if (survol && !(data.points || []).includes(survol)) survol = null; redessiner(); },
    donnees: () => data,
    detruire() { if (ro) ro.disconnect(); cancelAnimationFrame(rq); },
  };
}

// PATCH 19 — positions VERTICALES des étiquettes de niveaux (entrée, objectif, stop) : jamais superposées (écart minimal
// `ecart`, réduit seulement si la hauteur ne suffit pas), toujours dans [haut, bas], ordre des prix conservé, aussi
// près que possible du vrai prix. Les LIGNES restent tracées au vrai prix : seule l'étiquette se décale.
export function placerEtiquettes(ys, haut, bas, ecart = 18) {
  const n = ys.length;
  if (!n) return [];
  const e = n > 1 ? Math.min(ecart, (bas - haut) / (n - 1)) : ecart;
  const out = ys.map((y) => Math.min(bas, Math.max(haut, y)));
  for (let i = 1; i < n; i++) out[i] = Math.max(out[i], out[i - 1] + e);
  if (out[n - 1] > bas) {
    out[n - 1] = bas;
    for (let i = n - 2; i >= 0; i--) out[i] = Math.min(out[i], out[i + 1] - e);
  }
  return out;
}
