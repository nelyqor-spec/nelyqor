// PATCH 30 — Bilan quotidien, dossier vidéo TikTok, « Copier pour Claude » et export (iPhone).
// Affichage seulement : tous les chiffres viennent de /api/bilans (calculés par le moteur depuis son journal). Les
// graphiques PNG sont DESSINÉS ici à partir des mêmes données ; aucun point n'est inventé, aucun trou n'est comblé.

const C = { bg: "#050b18", card: "#0b1830", ligne: "rgba(110,170,255,.18)", texte: "#eaf3ff", mute: "#9db0cc",
  cyan: "#22d3ee", vert: "#34d399", rouge: "#fb7185" };

// ------------------------------------------------------------------ formats
export const fEur = (v, signe = true) => (v === null || v === undefined || !Number.isFinite(Number(v)) ? "—"
  : (signe && Number(v) > 0 ? "+" : "") + Number(v).toLocaleString("fr-FR", { style: "currency", currency: "EUR" }));
export const fPrix = (v) => (v === null || v === undefined || v === "" || !isFinite(Number(v)) ? "—"
  : Number(Number(v).toPrecision(6)).toLocaleString("fr-FR", { maximumFractionDigits: 10 }) + " €");
export const fPct = (v) => (v === null || v === undefined || !Number.isFinite(Number(v)) ? "—"
  : (Number(v) > 0 ? "+" : "") + (Number(v) * 100).toLocaleString("fr-FR", { maximumFractionDigits: 2 }) + " %");
export const heure = (ms) => (ms ? new Date(ms).toLocaleTimeString("fr-FR", { timeZone: "Europe/Paris", hour: "2-digit", minute: "2-digit" }) : "—");
export const jourLong = (j) => new Date(`${j}T12:00:00Z`).toLocaleDateString("fr-FR", { weekday: "long", day: "numeric", month: "long", year: "numeric", timeZone: "Europe/Paris" });
const cl = (v) => (Number(v) > 0 ? "good" : Number(v) < 0 ? "bad" : "");

// ------------------------------------------------------------------ vue
export function htmlBilan(r, liste, h) {
  const { esc, ICON } = h;
  const b = r.bilan, f = b.finances, a = b.activite, an = b.analyse || {}, d = r.dossier_video;
  const ligne = (k, v, c = "") => `<div class="row"><span>${k}</span><b class="${c}">${v}</b></div>`;
  const jours = [...(liste.provisoire ? [liste.provisoire] : []), ...(liste.finaux || [])];
  const ops = b.operations || [];
  return `<div class="pos-top"><button class="icon-btn" data-goto="accueil" aria-label="Retour">${ICON.back}</button><h1>Bilan du jour</h1><span></span></div>
  <div class="bq-jours" role="tablist" aria-label="Choisir une journée">${jours.slice(0, 31).map((j) => `<button type="button" class="bq-j ${j.jour === b.jour ? "on" : ""}" data-bq-jour="${esc(j.jour)}"><span>${esc(new Date(`${j.jour}T12:00:00Z`).toLocaleDateString("fr-FR", { day: "numeric", month: "short" }))}</span><b class="${cl(j.performance_eur)}">${esc(fEur(j.performance_eur))}</b>${j.statut === "provisoire" ? "<i>en cours</i>" : ""}</button>`).join("")}</div>
  <div class="card bq-hero"><p class="mute">${esc(jourLong(b.jour))} · ${b.statut === "final" ? "bilan final" : "bilan provisoire (journée en cours)"} · capital FICTIF</p>
    <div class="bq-perf ${cl(f.performance_eur)}">${esc(fEur(f.performance_eur))}<small>${esc(fPct(f.performance_pct))}</small></div>
    <p class="mute">Depuis le dernier départ : <b class="${cl(f.performance_cumulee_eur)}">${esc(fEur(f.performance_cumulee_eur))}</b> (${esc(fPct(f.performance_cumulee_pct))})</p>
    <div class="bq-actions"><button class="btn primary" id="bq-video">${ICON.robot} Préparer ma vidéo</button></div></div>
  <div class="card"><div class="card-t">${ICON.wallet}<span class="grow">Résultats financiers</span></div>
    ${ligne("Capital en début de journée", esc(fEur(f.capital_debut_eur, false)))}${ligne(b.statut === "final" ? "Capital final valorisé" : "Capital actuel valorisé", esc(fEur(f.capital_fin_eur, false)))}
    ${f.apports_nets_eur ? ligne("Apports de capital fictif (pas un gain)", esc(fEur(f.apports_nets_eur))) : ""}
    ${ligne("Bénéfices réalisés", esc(fEur(f.benefices_realises_eur)), "good")}${ligne("Pertes réalisées", esc(fEur(f.pertes_realisees_eur)), "bad")}
    ${ligne("Variation des positions ouvertes (latent)", esc(fEur(f.variation_latent_eur)), cl(f.variation_latent_eur))}
    ${ligne("Latent des positions encore ouvertes", esc(fEur(f.latent_fin_eur)), cl(f.latent_fin_eur))}
    ${ligne("Frais totaux", esc(fEur(f.frais_eur, false)))}${ligne("Résultat réalisé net après frais", esc(fEur(f.resultat_net_apres_frais_eur)), cl(f.resultat_net_apres_frais_eur))}
    ${ligne("Baisse maximale du jour (drawdown)", esc(fEur(f.drawdown_jour_eur, false)))}${ligne("Positions encore ouvertes", esc(f.positions_ouvertes))}
    ${(f.notes || []).map((n) => `<p class="reason">${esc(n)}</p>`).join("")}</div>
  <div class="card"><div class="card-t">${ICON.markets}<span class="grow">Activité</span></div>
    ${ligne("Cryptomonnaies analysées", esc(a.cryptos_analysees ?? "non enregistré"))}${ligne("Signaux détectés", `${esc(a.signaux_detectes)} · ${esc(a.signaux_acceptes)} acceptés · ${esc(a.signaux_refuses)} refusés`)}
    ${ligne("Achats / ventes", `${esc(a.achats)} / ${esc(a.ventes)}`)}${ligne("Clôtures gagnantes / perdantes", `${esc(a.clotures_gagnantes)} / ${esc(a.clotures_perdantes)}`)}
    ${ligne("Taux de réussite", esc(a.taux_reussite == null ? "—" : fPct(a.taux_reussite).replace("+", "")))}${ligne("Durée moyenne des positions", a.duree_moyenne_min == null ? "—" : `${esc(Math.round(a.duree_moyenne_min))} min`)}
    ${ligne("Délai moyen détection → achat", a.delai_moyen_detection_achat_s == null ? "—" : `${esc(a.delai_moyen_detection_achat_s)} s`)}
    ${Object.entries(a.strategies || {}).map(([s, x]) => ligne(`Stratégie ${esc(s)}`, `${esc(x.operations)} op. · <span class="${cl(x.resultat_net_eur)}">${esc(fEur(x.resultat_net_eur))}</span>`)).join("")}
    ${(a.refus_principaux || []).length ? `<p class="mute">Refus principaux : ${a.refus_principaux.map((x) => `${esc(x.motif)} (${esc(x.nombre)})`).join(" · ")}</p>` : ""}</div>
  <div class="card"><div class="card-t">${ICON.robot}<span class="grow">Ce que le robot a bien et mal fait</span></div>
    <h3 class="good">Bonnes décisions</h3><ul class="why">${(an.bonnes || []).map((x) => `<li><b>${esc(x.type)}</b> — ${esc(x.texte)}</li>`).join("") || "<li>Aucune relevée dans les données enregistrées.</li>"}</ul>
    <h3 class="bad">Mauvaises décisions</h3><ul class="why">${(an.mauvaises || []).map((x) => `<li><b>${esc(x.type)}</b> — ${esc(x.texte)}</li>`).join("") || "<li>Aucune relevée dans les données enregistrées.</li>"}</ul>
    ${an.abandon_total_eur ? `<p class="reason">Bénéfices rendus depuis les sommets : ${esc(fEur(an.abandon_total_eur, false))} (théorique).</p>` : ""}
    <p class="mute">${esc(an.avertissement || "")}</p></div>
  <div class="card"><div class="card-t">${ICON.swap}<span class="grow">Opérations (${ops.length})</span></div>
    ${ops.length ? ops.map((o, i) => `<details class="bq-op"><summary><span><b>${esc(o.marche)}</b> · ${esc(o.strategie)}<br><span class="mute">${esc(heure(o.heure_achat_ms))} → ${o.cloturee ? esc(heure(o.heure_vente_ms)) : "ouverte"}</span></span><b class="${cl(o.resultat_net_eur)}">${o.cloturee ? esc(fEur(o.resultat_net_eur)) : esc(fEur(o.valeur_actuelle_eur, false))}</b></summary>
      ${ligne("Détection / achat", `${esc(heure(o.heure_detection_ms))} / ${esc(heure(o.heure_achat_ms))}`)}${ligne("Prix d'achat · montant", `${esc(fPrix(o.prix_achat))} · ${esc(fEur(o.montant_investi_eur, false))}`)}
      ${ligne("Objectif initial (statistique, net)", esc(o.objectif_initial_net == null ? "non enregistré" : fPct(o.objectif_initial_net)))}
      ${ligne("Hausse maximale / baisse maximale", o.suivi_enregistre ? `${esc(fPct(o.hausse_max_brute))} / ${esc(fPct(o.baisse_max))}` : "non enregistrées (suivi antérieur au patch 30)")}
      ${o.cloturee ? ligne("Vente", `${esc(heure(o.heure_vente_ms))} à ${esc(o.prix_vente ?? "—")} €`) + ligne("Résultat net · rendement", `<span class="${cl(o.resultat_net_eur)}">${esc(fEur(o.resultat_net_eur))} · ${esc(fPct(o.rendement_net))}</span>`) + ligne("Rendu depuis le sommet", o.abandonne_eur == null ? "—" : esc(fEur(o.abandonne_eur, false))) + ligne("Durée", `${esc(Math.round(o.duree_min || 0))} min`) : ""}
      ${ligne("Frais", esc(fEur(o.frais_eur, false)))}
      ${o.raison_achat ? `<p class="mute">Achat : ${esc(o.raison_achat.join(" ; "))}</p>` : ""}${o.motif_vente ? `<p class="mute">Vente : ${esc(o.motif_vente)}</p>` : ""}
      ${(o.protection || []).length ? `<p class="mute">Protection : ${o.protection.map((p) => `${esc(heure(p.ts))} ${esc(fPrix(p.seuil))}`).join(" → ")}</p>` : ""}
      <button class="btn ghost" data-bq-graph="${i}">${ICON.markets} Graphique de la transaction</button><div class="bq-g" id="bq-g-${i}"></div></details>`).join("")
    : `<p class="mute">Aucune opération ce jour-là.</p>`}</div>
  ${d ? `<div class="card" id="bq-dossier" ${r.ouvert ? "" : "hidden"}><div class="card-t">${ICON.robot}<span class="grow">Dossier vidéo TikTok · 60 s · 9:16</span></div>
    <p class="reason">${esc(d.mention_simulation)}</p>
    <button class="btn primary" id="bq-copier">Copier pour Claude</button>
    <button class="btn ghost" id="bq-export">Exporter le dossier vidéo</button>
    <p class="mute" id="bq-etat" role="status"></p>
    <h3>Accroche (0–5 s)</h3><p>${esc(d.accroche)}</p>
    <h3>Découpage</h3>${d.decoupage.map((s) => `<div class="bq-seg"><b>${esc(s.debut_s)}–${esc(s.fin_s)} s · ${esc(s.partie)}</b><p>${esc(s.voix_off)}</p><p class="mute">Écran : ${esc(s.texte_ecran)} · ${esc(s.visuel)}</p></div>`).join("")}
    <h3>Chiffres clés</h3>${d.chiffres_cles.map((c) => ligne(esc(c.libelle), `${esc(c.valeur)}${c.detail ? ` <span class="mute">${esc(c.detail)}</span>` : ""}`)).join("")}
    <h3>Description TikTok</h3><p>${esc(d.description_tiktok)}</p></div>` : ""}`;
}

// ------------------------------------------------------------------ copie (iPhone : geste requis, repli sans API)
export async function copier(texte) {
  try { if (navigator.clipboard && window.isSecureContext) { await navigator.clipboard.writeText(texte); return true; } } catch (_) { /* repli */ }
  const t = document.createElement("textarea");
  t.value = texte; t.setAttribute("readonly", ""); t.style.position = "fixed"; t.style.opacity = "0"; t.style.fontSize = "16px";
  document.body.appendChild(t); t.focus(); t.select(); t.setSelectionRange(0, texte.length);
  let ok = false; try { ok = document.execCommand("copy"); } catch (_) { ok = false; }
  t.remove();
  return ok;
}

// ------------------------------------------------------------------ archive ZIP (sans compression, sans dépendance)
const CRC = (() => { const t = new Uint32Array(256); for (let n = 0; n < 256; n++) { let c = n; for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1; t[n] = c >>> 0; } return t; })();
export function crc32(u8) { let c = 0xffffffff; for (let i = 0; i < u8.length; i++) c = CRC[(c ^ u8[i]) & 0xff] ^ (c >>> 8); return (c ^ 0xffffffff) >>> 0; }
export function zip(fichiers) {   // fichiers : [{ nom, donnees: Uint8Array }]
  const enc = new TextEncoder(), parts = [], central = [];
  let off = 0;
  const d = new Date(), dt = ((d.getHours() << 11) | (d.getMinutes() << 5) | (d.getSeconds() >> 1)) & 0xffff, dd = (((d.getFullYear() - 1980) << 9) | ((d.getMonth() + 1) << 5) | d.getDate()) & 0xffff;
  for (const f of fichiers) {
    const nom = enc.encode(f.nom), c = crc32(f.donnees), n = f.donnees.length;
    const lh = new DataView(new ArrayBuffer(30));
    [[0, 0x04034b50, 4], [4, 20, 2], [6, 0x0800, 2], [8, 0, 2], [10, dt, 2], [12, dd, 2], [14, c, 4], [18, n, 4], [22, n, 4], [26, nom.length, 2], [28, 0, 2]]
      .forEach(([o, v, s]) => (s === 4 ? lh.setUint32(o, v, true) : lh.setUint16(o, v, true)));
    parts.push(new Uint8Array(lh.buffer), nom, f.donnees);
    const ch = new DataView(new ArrayBuffer(46));
    [[0, 0x02014b50, 4], [4, 20, 2], [6, 20, 2], [8, 0x0800, 2], [10, 0, 2], [12, dt, 2], [14, dd, 2], [16, c, 4], [20, n, 4], [24, n, 4], [28, nom.length, 2], [30, 0, 2], [32, 0, 2], [34, 0, 2], [36, 0, 2], [38, 0, 4], [42, off, 4]]
      .forEach(([o, v, s]) => (s === 4 ? ch.setUint32(o, v, true) : ch.setUint16(o, v, true)));
    central.push(new Uint8Array(ch.buffer), nom);
    off += 30 + nom.length + n;
  }
  const taille = central.reduce((s, x) => s + x.length, 0);
  const fin = new DataView(new ArrayBuffer(22));
  [[0, 0x06054b50, 4], [4, 0, 2], [6, 0, 2], [8, fichiers.length, 2], [10, fichiers.length, 2], [12, taille, 4], [16, off, 4], [20, 0, 2]]
    .forEach(([o, v, s]) => (s === 4 ? fin.setUint32(o, v, true) : fin.setUint16(o, v, true)));
  return new Blob([...parts, ...central, new Uint8Array(fin.buffer)], { type: "application/zip" });
}

// iPhone : feuille de partage (Enregistrer dans Fichiers, AirDrop…) ; sinon téléchargement classique
export async function partager(blob, nom) {
  const fichier = new File([blob], nom, { type: blob.type });
  if (navigator.canShare && navigator.canShare({ files: [fichier] })) {
    try { await navigator.share({ files: [fichier], title: nom }); return "partagé"; } catch (e) { if (e && e.name === "AbortError") return "annulé"; }
  }
  const u = URL.createObjectURL(blob), a = document.createElement("a");
  a.href = u; a.download = nom; document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(u), 30000);
  return "téléchargé";
}

// ------------------------------------------------------------------ graphiques PNG (canvas)
function toile(w, h) { const c = document.createElement("canvas"); c.width = w; c.height = h; const x = c.getContext("2d"); x.fillStyle = C.bg; x.fillRect(0, 0, w, h); return [c, x]; }
const png = (c) => new Promise((ok) => c.toBlob((b) => ok(b), "image/png"));
function titre(x, t, sous, w) {
  x.fillStyle = C.cyan; x.font = "700 44px -apple-system, Segoe UI, Roboto, sans-serif"; x.fillText(t, 60, 100);
  x.fillStyle = C.mute; x.font = "400 30px -apple-system, Segoe UI, Roboto, sans-serif"; x.fillText(sous, 60, 150);
  x.fillStyle = C.mute; x.font = "400 24px -apple-system, Segoe UI, Roboto, sans-serif"; x.textAlign = "right"; x.fillText("Simulation · capital fictif", w - 60, 100); x.textAlign = "left";
}
function ligneCourbe(x, pts, zone, couleur, marques = []) {
  if (pts.length < 2) { x.fillStyle = C.mute; x.font = "400 30px sans-serif"; x.fillText("Pas assez de points enregistrés pour tracer la courbe.", zone.x, zone.y + zone.h / 2); return; }
  const t0 = pts[0][0], t1 = pts[pts.length - 1][0], vs = pts.map((p) => p[1]).concat(marques.map((m) => m.prix));
  const lo = Math.min(...vs), hi = Math.max(...vs), dv = hi - lo || Math.abs(hi) * 0.01 || 1;
  const X = (t) => zone.x + ((t - t0) / (t1 - t0 || 1)) * zone.w, Y = (v) => zone.y + zone.h - ((v - lo) / dv) * zone.h;
  x.strokeStyle = C.ligne; x.lineWidth = 2; for (let i = 0; i <= 4; i++) { const yy = zone.y + (zone.h * i) / 4; x.beginPath(); x.moveTo(zone.x, yy); x.lineTo(zone.x + zone.w, yy); x.stroke(); }
  x.strokeStyle = couleur; x.lineWidth = 5; x.beginPath();
  pts.forEach((p, i) => { const fn = i === 0 || p[0] - pts[i - 1][0] > (t1 - t0) / 20 ? "moveTo" : "lineTo"; x[fn](X(p[0]), Y(p[1])); });  // trou = ligne interrompue
  x.stroke();
  x.fillStyle = C.mute; x.font = "400 26px sans-serif";
  x.fillText(hi.toPrecision(6), zone.x, zone.y - 12); x.fillText(lo.toPrecision(6), zone.x, zone.y + zone.h + 36);
  for (const m of marques) {
    if (m.t < t0 || m.t > t1) continue;
    x.fillStyle = m.couleur; x.beginPath(); x.arc(X(m.t), Y(m.prix), 16, 0, 7); x.fill();
    x.fillStyle = C.texte; x.font = "700 28px sans-serif"; x.fillText(m.label, Math.min(X(m.t) + 22, zone.x + zone.w - 180), Y(m.prix) - 20);
  }
}

export async function graphiques(r, courbeDe) {
  const b = r.bilan, d = r.dossier_video, out = [], notes = [];
  { // capital du jour
    const [c, x] = toile(1080, 1080); titre(x, "Capital fictif de la journée", jourLong(b.jour), 1080);
    ligneCourbe(x, b.courbe_capital || [], { x: 60, y: 230, w: 960, h: 720 }, C.cyan);
    out.push({ nom: "capital_jour.png", blob: await png(c) });
  }
  { // chiffres clés (format vertical)
    const [c, x] = toile(1080, 1920); titre(x, "Nelyqor Trading", jourLong(b.jour), 1080);
    let y = 300;
    for (const k of d.chiffres_cles) {
      x.fillStyle = C.card; x.fillRect(60, y - 70, 960, 190);
      x.fillStyle = C.mute; x.font = "400 34px sans-serif"; x.fillText(k.libelle, 100, y);
      const v = String(k.valeur); x.fillStyle = v.startsWith("+") ? C.vert : v.startsWith("−") ? C.rouge : C.texte;
      x.font = "800 64px sans-serif"; x.fillText(v, 100, y + 80);
      x.fillStyle = C.mute; x.font = "400 28px sans-serif"; x.textAlign = "right"; x.fillText(k.detail || "", 990, y + 80); x.textAlign = "left";
      y += 220;
    }
    out.push({ nom: "chiffres_cles.png", blob: await png(c) });
  }
  { // résultats par opération
    const ops = (b.operations || []).filter((o) => o.cloturee && o.resultat_net_eur != null);
    const [c, x] = toile(1080, 1080); titre(x, "Résultat net par opération", `${ops.length} opération(s) clôturée(s)`, 1080);
    if (!ops.length) { x.fillStyle = C.mute; x.font = "400 32px sans-serif"; x.fillText("Aucune opération clôturée.", 60, 540); }
    const m = Math.max(...ops.map((o) => Math.abs(o.resultat_net_eur)), 0.01), bw = Math.min(110, 900 / Math.max(1, ops.length)), base = 620;
    ops.forEach((o, i) => {
      const hgt = (Math.abs(o.resultat_net_eur) / m) * 330, xx = 80 + i * (bw + 12);
      x.fillStyle = o.resultat_net_eur >= 0 ? C.vert : C.rouge; x.fillRect(xx, o.resultat_net_eur >= 0 ? base - hgt : base, bw, hgt);
      x.save(); x.translate(xx + bw / 2, 1000); x.rotate(-Math.PI / 3); x.fillStyle = C.mute; x.font = "400 24px sans-serif"; x.fillText(o.marche.split("-")[0], 0, 0); x.restore();
    });
    x.strokeStyle = C.ligne; x.beginPath(); x.moveTo(60, base); x.lineTo(1020, base); x.stroke();
    out.push({ nom: "operations.png", blob: await png(c) });
  }
  // une courbe par opération retenue : prix RÉELS (courbe publiée par le service des graphiques), achat et vente marqués
  for (const [k, o] of Object.entries(d.operations_retenues || {})) {
    if (!o || out.some((f) => f.nom === `operation_${o.marche}.png`)) continue;
    const c = await toileOperation(o, k, courbeDe);
    if (!c) { notes.push(`operation_${o.marche}.png non produit : historique de prix couvrant l'opération indisponible`); continue; }
    out.push({ nom: `operation_${o.marche}.png`, blob: await png(c) });
  }
  return { fichiers: out, notes };
}

// graphique d'UNE opération (export et fiche) ; null si aucun historique réel ne couvre l'opération
export async function toileOperation(o, k, courbeDe) {
  const t0 = o.heure_achat_ms, t1 = o.heure_vente_ms || Date.now();
  let cd = null;
  for (const p of ["24h", "7j", "30j"]) {
    try { const v = await courbeDe(o.marche, p); if (v && v.disponible && v.points.length && v.points[0][0] <= t0) { cd = v; break; } } catch (_) { /* période suivante */ }
  }
  if (!cd) return null;
  const marge = Math.max(30 * 60e3, (t1 - t0) * 0.5);
  const pts = cd.points.filter((p) => p[0] >= t0 - marge && p[0] <= t1 + marge);
  if (pts.length < 2) return null;
  // cohérence : la courbe doit contenir les prix de l'opération (sinon autre échelle ou données démo) — rien d'inventé
  const ys = pts.map((p) => p[1]), lo = Math.min(...ys), hi = Math.max(...ys), pa = Number(o.prix_achat);
  if (!(pa >= lo * 0.9 && pa <= hi * 1.1)) return null;
  const [c, x] = toile(1080, 1080);
  titre(x, `${o.marche} · ${k === "meilleure" ? "meilleure opération" : k === "pire" ? "pire opération" : k === "abandon" ? "écart au sommet" : "opération"}`, `${cd.resolution_libelle || ""} · Bitvavo`, 1080);
  ligneCourbe(x, pts, { x: 60, y: 230, w: 960, h: 680 }, C.cyan, [
    { t: t0, prix: Number(o.prix_achat), couleur: C.cyan, label: `achat ${heure(t0)}` },
    ...(o.heure_vente_ms ? [{ t: t1, prix: Number(o.prix_vente), couleur: (o.resultat_net_eur || 0) >= 0 ? C.vert : C.rouge, label: `vente ${heure(t1)}` }] : [])]);
  if (o.resultat_net_eur != null) { x.fillStyle = o.resultat_net_eur >= 0 ? C.vert : C.rouge; x.font = "800 56px sans-serif"; x.fillText(`${fEur(o.resultat_net_eur)} (${fPct(o.rendement_net)})`, 60, 1010); }
  return c;
}

export async function exporter(r, courbeDe) {
  const enc = new TextEncoder();
  const g = await graphiques(r, courbeDe);
  const fichiers = Object.entries(r.fichiers).map(([nom, txt]) => ({ nom, donnees: enc.encode(txt) }));
  if (g.notes.length) fichiers.push({ nom: "graphiques_non_produits.txt", donnees: enc.encode(g.notes.join("\n")) });
  for (const f of g.fichiers) fichiers.push({ nom: `graphiques/${f.nom}`, donnees: new Uint8Array(await f.blob.arrayBuffer()) });
  return { blob: zip(fichiers), n: fichiers.length, nom: `nelyqor_video_${r.bilan.jour}.zip`, notes: g.notes };
}
