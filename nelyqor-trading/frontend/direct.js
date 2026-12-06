// Version 2026.12 — flux EN DIRECT d'un graphique (WebSocket de l'API, même origine, session obligatoire).
// Aucune donnée inventée : la bougie en formation est celle publiée par Bitvavo ; sans flux, le graphique reste sur
// les bougies clôturées et l'application l'indique (« différé »). Reconnexion automatique avec attente croissante.

export function fusionnerBougies(bougies, recues) {
  // remplace la bougie de même horodatage ou ajoute les plus récentes ; ne recule jamais dans le temps
  const out = bougies.slice();
  for (const b of recues || []) {
    const t = Number(b[0]);
    const i = out.length - 1;
    if (i >= 0 && Number(out[i][0]) === t) out[i] = b;
    else if (i < 0 || t > Number(out[i][0])) out.push(b);
  }
  return out;
}

// PATCH 18 : opts.transactions -> chaque transaction publique est poussée (courbes des périodes courtes) ;
// opts.depuis() -> heure de la dernière transaction déjà affichée, relue à CHAQUE (re)connexion : les transactions
// survenues pendant une coupure sont renvoyées par le serveur, aucune n'est perdue ni dupliquée.
export function fluxDirect(marche, unite, surMessage, surEtat = () => {}, opts = {}) {
  let ws = null, ferme = false, attente = 1000, minuteur = null, dernier = 0;
  const base = `${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/api/direct/${encodeURIComponent(marche)}?unite=${encodeURIComponent(unite)}`;
  const url = () => opts.transactions ? `${base}&transactions=1&depuis=${Math.max(0, Math.floor(Number(opts.depuis ? opts.depuis() : 0) || 0))}` : base;
  const ouvrir = () => {
    if (ferme) return;
    try { ws = new WebSocket(url()); } catch (_) { planifier(); return; }
    ws.onopen = () => { attente = 1000; dernier = Date.now(); surEtat("connecte"); };
    ws.onmessage = (ev) => {
      dernier = Date.now();
      try { const m = JSON.parse(ev.data); if (m && m.type === "direct") surMessage(m); } catch (_) { /* message ignoré */ }
    };
    ws.onclose = (ev) => {
      ws = null;
      if (ferme) return;
      if (ev.code === 4401) { surEtat("session"); return; }   // session expirée ou révoquée : pas de reconnexion
      surEtat(navigator.onLine === false ? "hors_ligne" : "reconnexion");
      planifier();
    };
    ws.onerror = () => { try { ws && ws.close(); } catch (_) { /* déjà fermé */ } };
  };
  const planifier = () => { clearTimeout(minuteur); minuteur = setTimeout(ouvrir, attente); attente = Math.min(30000, attente * 2); };
  // l'iPhone suspend les connexions en arrière-plan : reconnexion dès le retour au premier plan
  const visible = () => { if (document.visibilityState === "visible" && !ws && !ferme) { attente = 1000; ouvrir(); } };
  document.addEventListener("visibilitychange", visible);
  // PATCH 17 (P0) : connexion « ouverte » mais muette (coupure réseau non signalée, fréquente sur iPhone) : le serveur
  // envoie un signe de vie toutes les 15 s ; sans message depuis 35 s, la connexion est fermée puis rouverte
  const garde = setInterval(() => { if (ws && ws.readyState === 1 && dernier && Date.now() - dernier > 35000) { try { ws.close(); } catch (_) { /* déjà fermé */ } } }, 5000);
  const enLigne = () => { if (!ws && !ferme) { attente = 1000; clearTimeout(minuteur); ouvrir(); } };
  window.addEventListener("online", enLigne);
  // PATCH 18 : réseau perdu -> état affiché AUSSITÔT (pas « En direct » pendant 35 s), reconnexion au retour
  const horsLigne = () => { if (ferme) return; surEtat("hors_ligne"); try { ws && ws.close(); } catch (_) { /* déjà fermé */ } };
  window.addEventListener("offline", horsLigne);
  ouvrir();
  return {
    fermer() { ferme = true; clearTimeout(minuteur); clearInterval(garde); window.removeEventListener("online", enLigne); window.removeEventListener("offline", horsLigne); document.removeEventListener("visibilitychange", visible); try { ws && ws.close(); } catch (_) { /* déjà fermé */ } },
    vivant() { return !!ws && ws.readyState === 1 && Date.now() - dernier < 20000; },
  };
}
