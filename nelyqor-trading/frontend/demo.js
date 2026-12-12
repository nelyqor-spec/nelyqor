// Données FICTIVES du mode démo. Elles ne proviennent d'aucun compte et ne représentent aucun résultat ; les
// « actualités » de démonstration sont des EXEMPLES inventés, étiquetés comme tels, avec des liens example.com.
const now = Date.now();
const hist = Array.from({ length: 120 }, (_, i) => ({ t: now - (120 - i) * 3600e3, v: (100 + Math.sin(i / 9) * 2 - i * 0.01).toFixed(2) }));
const wave = (base, amp, n, k, drift) => Array.from({ length: n }, (_, i) => +(base * (1 + Math.sin(i / k) * amp + drift * i / n)).toFixed(6));
const mkt = (m, px, v, vol, el, amp, k, extra = {}) => ({ market: m, base: m.split("-")[0], eligible: el, reasons: el ? [] : ["liquidité insuffisante"], spread_bps: el ? 2.4 : 95,
  volume_24h_eur: vol, price: px, variation_24h: v, sparkline: wave(px / (1 + v), amp, 48, k, v), ...extra });
const data = {
  "/api/status": { etat: "SIMULATION", raison: "démo", mode: "simulation", reel_autorise_serveur: false, dernier_heartbeat: new Date().toLocaleString("fr-FR"), heartbeat_age_s: 12, moteur_vivant: true, moteur_perime: false, hard_limits_sha256: "demo000000000", version_parametres: "démo", serveur: { disque_libre_go: 30, charge: 0.2 }, ordres_inconnus: 0, flux_non_identifies: 0, phrase_activation_reel: "J'ACCEPTE DE PERDRE TOUT LE CAPITAL ENGAGE" },
  "/api/portfolio": { mode: "simulation", equity_eur: hist.at(-1).v, capital_initial_eur: "100", apports_nets_eur: "0", pnl_trading_eur: (hist.at(-1).v - 100).toFixed(2), twr: ((hist.at(-1).v - 100) / 100).toFixed(4), frais_eur: "0.41", cout_hebergement_estime_eur: "0.80", resultat_economique_eur: (hist.at(-1).v - 100.8).toFixed(2), historique: hist, positions: { "BTC-EUR": { strategy: "trend_following", stop: "81234.5" } }, protections: { "BTC-EUR": { protege: true, etat: "ACTIF", declencheur: "81234.5", raison: "démo" } }, positions_detail: { "BTC-EUR": { quantite: "0.0005", cout_moyen_eur: "84000" } }, pnl_realise_eur: "0.00", pnl_latent_eur: (hist.at(-1).v - 100).toFixed(2), pnl_note: "démo : chiffres fictifs", donnees: "DÉMO" },
  "/api/markets": { maj: "démo", note: "Données fictives.", rows: [
    mkt("BTC-EUR", 89347.2, 0.0124, 9.1e7, true, 0.01, 6, { propositions: [{ strategy: "momentum", action: "attendre", risk: 38, confidence: 22, edge: -0.002, reasons: ["avantage net estimé <= 0 après frais et incertitude"], label: "estimation non calibrée" }] }),
    mkt("ETH-EUR", 3214.8, 0.0087, 4.2e7, true, 0.012, 7),
    mkt("SOL-EUR", 142.68, 0.0231, 2.6e7, true, 0.02, 5),
    mkt("XRP-EUR", 2.42, 0.0065, 1.9e7, true, 0.015, 8),
    mkt("HYPE-EUR", 38.71, -0.0136, 8.7e6, true, 0.025, 4),
    mkt("ADA-EUR", 0.7412, -0.0042, 6.1e6, true, 0.018, 6),
    mkt("DOGE-EUR", 0.1834, 0.0311, 5.8e6, true, 0.03, 5),
    mkt("LINK-EUR", 17.92, -0.0088, 3.9e6, true, 0.02, 7),
    mkt("DOT-EUR", 5.31, 0.0012, 2.2e6, true, 0.015, 9),
    mkt("AVAX-EUR", 31.4, 0.0154, 2.0e6, true, 0.022, 6),
    mkt("XYZ-EUR", 0.0123, -0.051, 1200, false, 0.05, 3)] },
  "/api/strategies": { registre: [{ name: "breakout", version: "2026-11-25.1", status: "candidat" }, { name: "mean_reversion", version: "2026-11-25.1", status: "candidat" }, { name: "momentum", version: "démo", status: "simulation" }], experiences: [], rapport_lab: { source: "DÉMO", date: "—", buy_hold_btc: 0.05, resultats: [{ strategy: "momentum", holdout_net: -0.02, pf: 0.8, trades: 40, promu: false, non_satisfaits: ["profit_factor_>_1.2", "au_moins_100_transactions"] }] } },
  "/api/orders": { intentions: [], fills: [
    { id: "d1", ts: now - 2 * 3600e3, market: "BTC-EUR", side: "buy", amount: "0.0005", price: "84000", fee_eur: "0.1050", mode: "simulation" },
    { id: "d2", ts: now - 26 * 3600e3, market: "SOL-EUR", side: "sell", amount: "0.14", price: "139.20", fee_eur: "0.0487", mode: "simulation" },
    { id: "d3", ts: now - 30 * 3600e3, market: "SOL-EUR", side: "buy", amount: "0.14", price: "135.10", fee_eur: "0.0473", mode: "simulation" }] },
  "/api/flows": [],
  "/api/actualites": { disponible: true, genere_ms: now - 4 * 60e3, note: "DÉMO : exemples fictifs d'actualités (aucune n'est réelle).",
    traduction: { disponible: true, moteur: "démo" }, filtrage: { recues: 9, obsoletes: 2, hors_sujet: 2, doublons: 1, affichees: 4 },
    regles: { langue: "Titres et extraits traduits automatiquement en français par un moteur LOCAL ; une traduction douteuse est rejetée et l'original affiché.", impact: "Impact POTENTIEL déduit de mots-clés d'événements : piratage, faillite, radiation, poursuite → baissier ; ETF approuvé, cotation, adoption → haussier ; analyse → neutre ; sinon indéterminé. Ni prévision ni conseil.", importance: "« Élevée » : source officielle, au moins 3 éditeurs indépendants, ou thème majeur. « Moyenne » : 2 éditeurs, ou une crypto citée. Sinon « faible ». Aucun niveau de confiance n'est attribué.", fiabilite: "« Source officielle » et « corroborée par N éditeurs indépendants » sont deux constats distincts.", influence: "Les actualités n'influencent AUCUNE décision de trading : affichage seulement." },
    actualites: [
      { id: "n1", titre: "Fictional example: regulator approves spot bitcoin ETF as inflows hit a record", titre_fr: "Exemple fictif : un régulateur approuve un ETF bitcoin au comptant, les entrées atteignent un record", url: "https://example.com/demo-1", source: "exemple.org", editeurs: ["exemple.org", "exemple.net", "exemple.com"], date_ms: now - 38 * 60e3, date_publication_ms: now - 38 * 60e3, date_recuperation_ms: now - 20 * 60e3, date_type: "publication", cryptos: ["BTC"], themes: ["ETF"], extrait: "Example text.", impact: "haussier", impact_explication: "événement de type « approbation ou lancement d'un ETF, entrées de capitaux » : soutien possible des cryptos citées", importance: "elevee", analyse: ["Reprise par 3 éditeurs indépendants"], fiabilite: { officiel: false, editeurs_independants: 3, libelle: "Corroborée par 3 éditeurs indépendants (aucune source officielle)" }, traduction: { statut: "traduit", moteur: "démo" }, resume_fr: ["Texte d'exemple : en démonstration, aucun article réel n'est affiché.", "Cryptos concernées : BTC.", "Impact potentiel haussier — approbation d'un ETF : soutien possible des cryptos citées.", "Corroborée par 3 éditeurs indépendants (aucune source officielle)."] },
      { id: "n2", titre: "Exemple fictif : une plateforme annonce un piratage de portefeuille chaud, 12 millions de dollars dérobés", titre_fr: "Exemple fictif : une plateforme annonce un piratage de portefeuille chaud, 12 millions de dollars dérobés", url: "https://example.com/demo-2", source: "exemple.net", editeurs: ["exemple.net"], date_ms: now - 3 * 3600e3, date_publication_ms: now - 3 * 3600e3, date_recuperation_ms: now - 2.5 * 3600e3, date_type: "publication", cryptos: ["ETH"], themes: ["piratage"], extrait: "Texte d'exemple.", impact: "baissier", impact_explication: "événement de type « piratage ou vol de fonds » : pression baissière possible sur les cryptos citées", importance: "elevee", analyse: ["Une seule source à ce stade (non corroborée)", "Thème de risque : piratage"], fiabilite: { officiel: false, editeurs_independants: 1, libelle: "Source unique, non corroborée" }, traduction: { statut: "original_fr" }, resume_fr: ["Texte d'exemple.", "Cryptos concernées : ETH.", "Impact potentiel baissier — piratage ou vol de fonds.", "Source unique, non corroborée."] },
      { id: "n3", titre: "Exemple fictif : un régulateur publie une consultation sur les cryptoactifs", titre_fr: "Exemple fictif : un régulateur publie une consultation sur les cryptoactifs", url: "https://example.com/demo-3", source: "exemple.gouv", editeurs: ["exemple.gouv"], date_ms: now - 5 * 3600e3, date_publication_ms: now - 5 * 3600e3, date_recuperation_ms: now - 4 * 3600e3, date_type: "publication", cryptos: [], themes: ["réglementation"], extrait: "", impact: "indetermine", impact_explication: "aucun événement caractérisé par les règles : impact indéterminé", importance: "moyenne", analyse: ["Confirmée par une source officielle"], fiabilite: { officiel: true, editeurs_independants: 1, libelle: "Source officielle" }, traduction: { statut: "original_fr" }, resume_fr: ["Exemple fictif : un régulateur publie une consultation sur les cryptoactifs", "Impact potentiel indéterminé — aucun événement caractérisé.", "Source officielle."] },
      { id: "n4", titre: "Fictional example: weekly bitcoin price analysis, what to know", titre_fr: null, url: "https://example.com/demo-4", source: "exemple.com", editeurs: ["exemple.com"], date_ms: now - 9 * 3600e3, date_publication_ms: null, date_recuperation_ms: now - 9 * 3600e3, date_type: "réception par le robot", cryptos: ["BTC"], themes: [], extrait: "Example text kept in its original language.", impact: "neutre", impact_explication: "analyse, avis ou récapitulatif sans événement : pas d'effet direct attendu", importance: "faible", analyse: ["Une seule source à ce stade (non corroborée)"], fiabilite: { officiel: false, editeurs_independants: 1, libelle: "Source unique, non corroborée" }, traduction: { statut: "indisponible" }, resume_fr: null }] },
};

// Onglet Stratégies (mise à jour « Stratégies ») : contenu FICTIF de démonstration.
data["/api/robot"] = { filtres_actifs: [], profil: { actif: "automatique", libelle: "Gestion automatique du risque", automatique: true, historique: [],
  description: { mode: "automatique", libelle: "Gestion automatique du risque", resume: "Le robot détermine lui-même, pour chaque opportunité, le risque, la solidité statistique, le potentiel après frais, la perte possible, la volatilité, la liquidité, le montant et la protection.",
    regles: ["Une opportunité plus risquée reçoit un montant plus faible, si son espérance nette démontrée et sa protection le permettent.", "Un risque faible ne suffit pas : la taille n'est pleine que si l'espérance nette atteint au moins deux fois le coût aller-retour.", "L'exigence statistique n'est jamais abaissée.", "Les bornes immuables du serveur et le Guardian s'appliquent toujours.", "Le mode réel reste désactivé."] } },
  explication: { ts: now - 40e3, mode: "simulation", etat: "SIMULATION", profil: { nom: "automatique", libelle: "Gestion automatique du risque" }, filtres_actifs: [], surveilles: 11, eligibles: 10,
    analyses: ["BTC-EUR", "ETH-EUR", "SOL-EUR", "XRP-EUR", "HYPE-EUR", "ADA-EUR", "DOGE-EUR", "LINK-EUR", "DOT-EUR", "AVAX-EUR"], non_eligibles: [{ raison: "liquidité insuffisante", n: 1 }],
    n_signaux: 3, n_achats: 0, n_refuses: 3,
    opportunites: [
      { marche: "SOL-EUR", strategie: "breakout", statut: "refusée", motif: "risque", motif_libelle: "Risque trop élevé : perte au stop au-delà du budget, ou rester en euros est préférable", raisons: ["l'objectif log-croissance/CVaR préfère rester en euros (J(f) <= 0)"], risque: 41, avantage_prudent: 0.0012 },
      { marche: "BTC-EUR", strategie: "momentum", statut: "refusée", motif: "seuil_statistique", motif_libelle: "Seuil statistique non atteint : avantage net non démontré (t sous le seuil corrigé)", raisons: ["avantage net non démontré : t = 1.84 < seuil 3.95 (corrigé des tests multiples)"], risque: 38, avantage_prudent: -0.0021 },
      { marche: "DOGE-EUR", strategie: "rebound", statut: "refusée", motif: "historique_insuffisant", motif_libelle: "Pas assez de signaux passés pour une estimation fiable", raisons: ["seulement 9 signaux passés indépendants (< 20) : pas d'estimation fiable"], risque: 55, avantage_prudent: 0 }],
    refus_par_motif: [{ motif: "seuil_statistique", libelle: "Seuil statistique non atteint : avantage net non démontré (t sous le seuil corrigé)", n: 1 }, { motif: "risque", libelle: "Risque trop élevé : perte au stop au-delà du budget, ou rester en euros est préférable", n: 1 }, { motif: "historique_insuffisant", libelle: "Historique insuffisant pour une estimation fiable (moins de 20 cycles)", n: 1 }],
    ventes: [], conservees: [{ market: "BTC-EUR", action: "conserver", reasons: ["thèse intacte"] }],
    pourquoi: ["DÉMO : 3 signaux détectés, tous refusés — motif principal : gain attendu insuffisant après frais. Attendre est l'option par défaut tant que le gain net n'est pas démontré.", "1 position conservée : thèse intacte, stop chez l'échange maintenu."],
    risque: { exposition_part: 0.21, exposition_niveau: "faible", positions: 1, risque_signaux_moyen: 44.7, risque_signaux_niveau: "modéré", note: "score de risque expérimental (0-100), non calibré : ce n'est pas une probabilité de perte" },
    horaires: { derniere_analyse_ms: now - 40e3, prochaine_analyse_ms: now + 20e3, prochaine_analyse_note: "cycle de décision toutes les 60 s environ, tant que le moteur tourne", prochaine_bougie_ms: (Math.floor(now / 300e3) + 1) * 300e3, prochaine_bougie_libelle: "Prochaine bougie 5 min", prochaine_bougie_note: "décision continue : à chaque bougie 5 min clôturée, chaque marché est réévalué sur une bougie d'une heure glissante qui se termine à cette minute (plus d'attente de l'heure pleine)", cadence: "glissante" } } };
data["/api/laboratoire"] = { filtres_actifs: [], filtres: [{ nom: "technique", libelle: "Pilier technique (pas d'achat en tendance baissière alignée)" }, { nom: "statistique", libelle: "Pilier statistique (pas d'achat en volatilité extrême)" }, { nom: "historique", libelle: "Pilier historique (stratégie gagnante par le passé sur cette crypto)" }, { nom: "trois_piliers", libelle: "Trois piliers réunis" }, { nom: "actualites", libelle: "Actualités négatives (aucun achat dans les 24 h)" }],
  laboratoire: { disponible: true, version: "démo", genere_ms: now - 5 * 3600e3, source: "DÉMO : données fictives", marches: ["BTC-EUR", "ETH-EUR", "SOL-EUR"], periode: { jours: 210 },
    verdicts_filtres: [{ filtre: "technique", valide: false, raison: "validé pour 1 stratégie(s) sur 6 : non activable globalement" }, { filtre: "statistique", valide: false, raison: "validé pour 0 stratégie(s) sur 6 : non activable globalement" }, { filtre: "historique", valide: false, raison: "validé pour 0 stratégie(s) sur 6 : non activable globalement" }, { filtre: "trois_piliers", valide: false, raison: "validé pour 0 stratégie(s) sur 6 : non activable globalement" }],
    actualites: { valide: false, raison: "données insuffisantes (4 entrée(s) concernée(s), 30 requises)" } },
  retour_experience: { n: 2, par_categorie: { reussite: 1, perte_normale: 1 }, libelles: { reussite: "Réussite", perte_normale: "Perte normale : aléa prévu par la stratégie, pas une erreur" },
    lecons: ["DÉMO — momentum : 1 perte(s) sur 2 restent dans la dispersion annoncée — ce ne sont pas des erreurs, la stratégie les prévoit."] } };
const PIL = { disponible: true, technique: { lecture: "favorable", constats: ["tendance haussière : prix au-dessus des moyennes 50 h et 200 h, alignées", "élan MACD positif", "RSI 14 : 61", "ADX 14 : 27 (tendance marquée)"] },
  statistique: { lecture: "neutre", constats: ["volatilité annualisée (24 h) : 38 %, plus haute que 55 % de son propre historique chargé", "autocorrélation horaire +0.02, non significative (seuil ±0.09) : pas de mémoire exploitable", "perte horaire moyenne dans les 5 % pires heures : 1.10 %"] },
  historique: { lecture: "neutre", constats: ["momentum : 31 signaux passés sur cette crypto, résultat moyen +0.12 % après frais (52 % gagnants)", "simulation : aucune transaction terminée sur cette crypto"] },
  synthese: { lecture: "neutre", note: "DÉMO : indication non calibrée, pas une probabilité ni une prévision ; n'intervient pas dans les décisions actives" } };
for (const r of data["/api/markets"].rows) if (r.eligible) r.piliers = { technique: "favorable", statistique: "neutre", historique: "neutre", synthese: r.variation_24h > 0.01 ? "favorable" : "neutre" };
// courbe de démonstration (FICTIVE, étiquetée) : reprend l'historique de démo ci-dessus
data["/api/portfolio/courbe"] = { periode: "7j", mode: "simulation", capital_initial_eur: "100", source: "démo : données fictives",
  points: hist.map((x) => ({ ...x, ref: "100" })),
  marqueurs: [{ t: hist[40].t, cote: "achat", marche: "BTC-EUR", montant_eur: "20.00", prix: "84000" },
    { t: hist[90].t, cote: "vente", marche: "ETH-EUR", montant_eur: "12.40", prix: "3100" }] };
// fiche de position de démonstration (FICTIVE) : bougies synthétiques étiquetées démo
const bougiesDemo = (n, pas, p0) => { let p = p0; return Array.from({ length: n }, (_, i) => { const o = p; p = +(p * (1 + Math.sin(i / 7) * 0.004 + 0.0004)).toPrecision(8); return [Math.floor(now / pas) * pas - (n - 1 - i) * pas, o, Math.max(o, p) * 1.002, Math.min(o, p) * 0.998, p, 10]; }); };
const POS = { marche: "BTC-EUR", mode: "simulation", frais_taux: "0.0025", securisation: {"disponible": true, "methode": "hybride", "active": true, "activation": 0.02, "pic": 87300.0, "pic_ms": 360000, "gain_max_brut": 0.03928571428571437, "gain_max_net": 0.03306814214463838, "baisse_max": 0.0, "seuil": 85680.0, "stop_initial": 81234.5, "gain_actuel_net": 0.022417955112219445, "abandonne_depuis_sommet": 0.010650187032418934, "gain_protege_net": 0.013897805486284387, "type_protection": "sécurisation des gains", "note": "seuil de déclenchement, pas un prix d'exécution garanti (glissement, gaps, suspension possibles)", "reglage": "simulation", "stop_securise": 85680.0, "objectif_initial": {"net": 0.031, "prix": 87038.11, "positif": true, "note": "DÉMO : 75e centile fictif, appliqué au prix moyen d'achat réel ; pas un ordre"}}, // PATCH 30 : DÉMO, calculé par le vrai moteur sur une suite de prix fictive
  meta: { strategy: "trend_following", stop: "81234.5" },
  graphique: { ts: now, prix: 86400, bougies: Object.fromEntries([["1m", 6e4], ["5m", 3e5], ["15m", 9e5], ["1h", 36e5], ["4h", 144e5], ["1d", 864e5]].map(([k, v]) => [k, bougiesDemo(120, v, 83500)])) },
  ouverture: { ts: now - 5 * 3600e3, strategie: "trend_following", type_ordre: "limit", montant_eur: "42.00", raisons: ["démo : exemple fictif de raison enregistrée"],
    risque: 32, confiance: 61, details: { esperance_nette: 0.0041, n_signaux_independants: 37, t_statistique: 1.4, regime: "haussier", cout_aller_retour: 0.006, profil: "automatique",
      objectifs: { prix_favorable: 89100 }, stop: 81234.5 }, sortie: { max_bougies_1h: 48 } },
  stops: [{ ts: now - 5 * 3600e3, statut: "awaitingTrigger", type: "stopLoss", declencheur: "81234.5" }],
  executions: [{ ts: now - 5 * 3600e3, side: "buy", amount: "0.0005", price: "84000", fee_eur: "0.11" }], cloturees: [] };

// PATCH 14 (accueil) — trois portefeuilles de DÉMONSTRATION (FICTIFS, étiquetés) pour l'aperçu de la nouvelle page
const pfDemo = (cle, nom, sous, cap, amp, k) => {
  const pts = Array.from({ length: 96 }, (_, i) => [now - (96 - i) * 15 * 60e3, +(cap * (1 + Math.sin(i / k) * amp + 0.03 * i / 96)).toFixed(2)]);
  const v = pts.at(-1)[1];
  return { cle, nom, sous_titre: sous, capital_initial_eur: String(cap), valeur_eur: String(v), resultat_eur: (v - cap).toFixed(2), rendement: (v / cap - 1).toFixed(6),
    disponible_eur: (v * 0.6).toFixed(2), investi_eur: (v * 0.4).toFixed(2), frais_eur: "0.40", debut_ms: now - 6 * 86_400_000, debut_note: "démo : date fictive",
    suivi_depuis_ms: pts[0][0], strategie: cle === "principal" ? "Stratégie actuelle (démo)" : "Trading adaptatif — observation (démo)", positions: [], transactions: [], operations: 0, points: pts };
};
const pfs = [pfDemo("principal", "Principal", "Stratégie actuelle", 500, 0.006, 7), pfDemo("500", "Adaptatif 500", "Trading court terme", 500, 0.008, 5), pfDemo("100", "Adaptatif 100", "Petit capital", 100, 0.009, 6)];
const totPts = pfs[0].points;   // PATCH 15 : portefeuille principal seul ; adaptatifs archivés
const totV = totPts.at(-1)[1];
data["/api/portefeuilles"] = { periode: "24h", mode: "simulation", portefeuilles: pfs.slice(0, 1),
  archives: pfs.slice(1).map((a) => ({ ...a, archive: true, arrete_ms: now - 3600e3 })),
  total: { capital_initial_eur: "500", valeur_eur: String(totV), resultat_eur: (totV - 500).toFixed(2), rendement: (totV / 500 - 1).toFixed(6), points: totPts, depuis_ms: totPts[0][0] },
  note: "DÉMO : portefeuille principal fictif ; portefeuilles adaptatifs archivés (chiffres inventés pour l'aperçu).", source: "démo : données fictives" };


// PATCH 14.1 — historique de DÉMONSTRATION (fictif, étiqueté) : une position vendue, une en cours
const exA = (id, ts, q, px, fr, r, nature = "ouverture") => ({ id, ts, sens: "achat", nature, quantite: String(q), prix: String(px), montant_eur: (q * px).toFixed(4), frais_eur: String(fr), raisons: r });
const HDEMO = [
  { id: "demo-v1", portefeuille: "principal", marche: "SOL-EUR", statut: "vendu", ouverture_ms: now - 8 * 3600e3, cloture_ms: now - 90 * 60e3, duree_ms: 6.5 * 3600e3,
    strategie: "démo", achats: 1, ventes_partielles: 0, quantite_achetee: "0.16", quantite_vendue: "0.16", quantite_restante: "0", prix_achat_moyen: "125", prix_vente_moyen: "129.625",
    investi_eur: "20.0000", recupere_eur: "20.7400", frais_achat_eur: "0.0500", frais_vente_eur: "0.0500", frais_eur: "0.1000", resultat_net_eur: "0.6400", rendement: "0.032000",
    executions: [exA("d1", now - 8 * 3600e3, 0.16, 125, 0.05, ["démo : raison fictive"]), { id: "d2", ts: now - 90 * 60e3, sens: "vente", nature: "vente_complete", quantite: "0.16", prix: "129.625", montant_eur: "20.7400", frais_eur: "0.05", raisons: ["démo : protection des gains"] }] },
  { id: "demo-o1", portefeuille: "principal", marche: "ETH-EUR", statut: "en_cours", ouverture_ms: now - 3 * 3600e3, strategie: "démo", achats: 2, ventes_partielles: 0,
    quantite_achetee: "0.01", quantite_vendue: "0", quantite_restante: "0.01", prix_achat_moyen: "2000", investi_eur: "20.0000", frais_achat_eur: "0.0500", frais_vente_eur: "0.0000", frais_eur: "0.0500",
    prix_actuel: 2050, valeur_actuelle_eur: "20.5000", resultat_latent_eur: "0.4500", rendement_latent: "0.022444", resultat_realise_eur: "0.0000",
    executions: [exA("d3", now - 3 * 3600e3, 0.006, 1990, 0.03, null), exA("d4", now - 2 * 3600e3, 0.004, 2015, 0.02, ["démo"], "renfort")] }];
data["/api/historique"] = { positions: HDEMO.filter((x) => x.statut === "en_cours"), total: 1, suivant: false, compteurs: { en_cours: 1, vendus: 1 }, onglet: "en_cours", periode: "tout",
  bilan: { clotures: 1, gagnantes: 1, perdantes: 0, taux_reussite: "1", benefice_net_eur: "0.64", frais_eur: "0.10" } };
const HV = { ...data["/api/historique"], positions: HDEMO.filter((x) => x.statut === "vendu"), onglet: "vendus" };

export function DEMO(path) {
  if (path === "/api/bilans" || path.startsWith("/api/bilans/")) // PATCH 30 : bilan DÉMO (journal fictif passé par le vrai code du bilan)
    return fetch("./demo_bilan.json?v=20261212-30").then((r) => r.json()).then((d) => (path === "/api/bilans" ? d.liste : d.jour));
  if (path.startsWith("/api/historique/")) { const id = decodeURIComponent(path.split("/").pop()); const p = HDEMO.find((x) => x.id === id) || HDEMO[0];
    return Promise.resolve({ position: structuredClone(p), graphique: { points: Array.from({ length: 12 }, (_, k) => [p.ouverture_ms - 3600e3 + k * 3600e3 * 0.8, Number(p.prix_achat_moyen) * (1 + Math.sin(k) * 0.02)]),
      marqueurs: p.executions.map((e) => ({ ts: e.ts, prix: e.prix, sens: e.sens, nature: e.nature })), source: "démo : cours fictifs" } }); }
  if (path.startsWith("/api/historique?")) { const q = new URLSearchParams(path.split("?")[1]); const r = structuredClone(q.get("onglet") === "vendus" ? HV : data["/api/historique"]);
    return Promise.resolve({ ...r, periode: q.get("periode") }); }
  if (path === "/api/positions/cloturees") return Promise.resolve({ positions: [] });
  if (path === "/api/diagnostic") return Promise.resolve({ t: new Date().toLocaleString("fr-FR"), note: "démo : données fictives",
    version: { version: "2026.12.0", commit_en_service: "demo00000000", commit_du_depot: "demo00000000", coherent: true, mise_a_jour_en_cours: false },
    moteur_principal: { vivant: true, dernier_battement_age_s: 4, dernier_cycle_age_s: 4, boucle_figee: false, mode: "simulation", marches_suivis: 42, derniere_erreur: null, bougies_non_relues: 0, disque: { niveau: "ok", libre_mo: 30000 } },
    donnees_de_marche: { etat_donnees: "fraiches", donnees_fraiches: true, donnees_age_s: 3, seuil_fraicheur_s: 15 },
    bitvavo: { lecture_des_prix: "ok", flux_fige: false, websocket: { connecte: true, vivant: true, marches: 12, dernier_message_age_s: 0.4, reconnexions: 0 } },
    moteur_essai: { demarre: true, age_s: 20, perime: false, portefeuilles: 14 },
    protections: { positions_suivies: 2, non_protegees: [], alertes_arret_protection_24h: 0 },
    ressources: { disque_libre_go: 30, disque_total_go: 80, charge_1min: 0.3, memoire_go: { MemTotal: 4.1, MemAvailable: 1.9 } },
    reel: { autorise_cote_serveur: false, mode: "simulation" }, dernieres_alertes: [] });
  if (path === "/api/essai") return Promise.resolve({ disponible: true, isole: true, additionne_au_principal: false, trading_reel: false,
    note: "DÉMO : portefeuilles expérimentaux fictifs, isolés, jamais additionnés au portefeuille principal.", age_ms: 4000, perime: false,
    marches: ["BTC-EUR", "ETH-EUR"], mesures: { cycles: 42, surveillance_s: 1 },
    portefeuilles: [{ nom: "MS_pre_100", methode: "MS_pre", capital: "100", valeur: "100.00", resultat: "0.00", tresorerie: "100.00", achats: 0, ventes: 0, frais_eur: "0.00", positions: [], evaluations: 42, signaux: 0, demarrages: 1 },
      { nom: "HASARD_500", methode: "HASARD", capital: "500", valeur: "497.10", resultat: "-2.90", tresorerie: "397.10", achats: 1, ventes: 0, frais_eur: "0.25", positions: ["ETH-EUR"], evaluations: 42, signaux: 1, demarrages: 1 }] });
  if (path.startsWith("/api/positions/")) return Promise.resolve(structuredClone(POS));
  if (path === "/api/ia/recherche") return Promise.resolve({ analyse: { marches: {} }, apprentissage: [], observations: { total: 0, avec_issue: 0, refusees: 0 }, strategies_autorisees: [], etudes: null, note: "Mode démonstration." });
  if (path.startsWith("/api/graphique/")) { // PATCH 15b : courbe DÉMO explicitement étiquetée (aucune donnée de marché)
    const q = new URLSearchParams(path.split("?")[1] || ""), u = q.get("unite") || "1d", pas = { "15m": 9e5, "1h": 36e5, "4h": 144e5, "1d": 864e5 }[u];
    const t0 = Math.floor(Date.now() / pas) * pas - 400 * pas, bs = [];
    for (let i = 0; i < 400; i++) { const p = 100 + 20 * Math.sin(i / 25) + i / 20; bs.push([t0 + i * pas, p, p * 1.012, p * 0.988, p * 1.004, 1000 + 400 * Math.abs(Math.sin(i / 7))]); }
    return Promise.resolve({ marche: decodeURIComponent(path.split("/")[3].split("?")[0]), unite: u, devise: "EUR", disponible: true, bougies: bs,
      source: "DÉMONSTRATION — données fictives, aucune valeur de marché", historique_complet: true, plus_ancien_disponible: false, niveaux: { supports: [], resistances: [], methode: "démo" }, note: "Mode démonstration." });
  }
  if (path.startsWith("/api/courbe/")) { // PATCH 18 : courbe DÉMO explicitement étiquetée (aucune donnée de marché)
    const q = new URLSearchParams(path.split("?")[1] || ""), per = q.get("periode") || "24h";
    const duree = { "1m": 6e4, "5m": 3e5, "15m": 9e5, "1h": 36e5, "4h": 144e5, "24h": 864e5, "7j": 6048e5, "30j": 2592e6, "90j": 7776e6, "1a": 31536e6, tout: 15768e7 }[per] || 864e5;
    const mk = decodeURIComponent(path.split("/")[3].split("?")[0]), ref = mk === "BTC-EUR" ? 85400 : mk === "ETH-EUR" ? 3214.8 : 100;
    const n = 200, fin = Date.now(), debut = fin - duree, pts = [];
    for (let i = 0; i <= n; i++) pts.push([Math.round(debut + (i * duree) / n), +(ref * (0.985 + 0.012 * Math.sin(i / 17) + i / 8000)).toFixed(4)]);
    const base = pts[0][1], der = pts[n][1];
    return Promise.resolve({ marche: decodeURIComponent(path.split("/")[3].split("?")[0]), periode: per, disponible: true, points: pts, queue: null,
      resolution: "1m", resolution_libelle: "démonstration", trace: "ligne", unite_direct: "1m", pas_ms: 6e4, duree_ms: duree, debut_ms: debut, fin_ms: fin,
      couverture_complete: true, debut_donnees_ms: debut, base, dernier: der, dernier_ms: fin, variation_eur: der - base, variation_pct: (der / base - 1) * 100,
      source: "DÉMONSTRATION — données fictives, aucune valeur de marché" });
  }
  if (path.startsWith("/api/strategies/apprentissage")) return Promise.resolve({ mode: "simulation", positions_cloturees: 2, meilleures: [], pires: [],
    par_strategie_et_regime: [{ strategie: "momentum", regime: "haussier", positions: 2, resultat_eur: 4.1, rendement_moyen: 0.01, taux_reussite: 0.5, echantillon_suffisant: false }],
    note: "DÉMONSTRATION — chiffres fictifs." });
  if (path.startsWith("/api/opportunites_manquees")) return Promise.resolve({ disponible: true, en_suivi: 1, classees: 3, manquees: 1, erreurs_probables: 0,
    par_cause: [{ cause: "garde", libelle: "seuil statistique non atteint (garde du moteur)", total: 2, hausses_reelles: 1, fausses_alertes: 1 },
      { cause: "aucun_signal", libelle: "aucune stratégie n'a signalé (règles d'entrée non remplies)", total: 1, hausses_reelles: 0, fausses_alertes: 1 }],
    dernieres: [], note: "DÉMONSTRATION — aucune donnée réelle." });
  if (path.startsWith("/api/strategies/activite")) { // PATCH 23 : activité DÉMO explicitement étiquetée
    const c = (nom, libelle, etat, o = {}) => ({ nom, libelle, etat, marches_surveilles: etat === "active" ? 171 : 0, positions_ouvertes: [], achats: 0, ventes: 0,
      positions_cloturees: 0, resultat_realise_eur: "0.00", taux_reussite: null, dernier_signal: null, dernier_achat: null, dernier_refus: null, derniere_vente: null, ...o });
    const t = Date.now();
    return Promise.resolve({ mode: "simulation", note: "DÉMONSTRATION — chiffres fictifs, aucune transaction réelle.", strategies: [
      c("momentum", "momentum", "active", { positions_ouvertes: ["BTC-EUR"], achats: 3, ventes: 2, positions_cloturees: 2, resultat_realise_eur: "4.10", taux_reussite: 0.5,
        dernier_signal: { ts: t - 6e5, marche: "BTC-EUR", action: "acheter", acceptee: true, raisons: ["signal confirmé (démo)"] } }),
      c("breakout", "breakout", "active", { dernier_refus: { ts: t - 9e5, marche: "ETH-EUR", action: "acheter", acceptee: false, raisons: ["garde statistique non passée (démo)"] } }),
      c("retournement", "Retournement de tendance", "laboratoire (désactivée)"), c("creux_reprise", "Achat du creux après reprise confirmée", "laboratoire (désactivée)")] });
  }
  if (path.startsWith("/api/marqueurs/")) { // PATCH 23 : marqueurs DÉMO (aucune exécution réelle)
    const mk = decodeURIComponent(path.split("/")[3].split("?")[0]), ref = mk === "BTC-EUR" ? 85400 : mk === "ETH-EUR" ? 3214.8 : 100, t = Date.now();
    return Promise.resolve({ marche: mk, mode: "simulation", marqueurs: [
      { t: t - 18 * 36e5, prix: ref * 0.986, sens: "achat", strategie: "momentum", nature: "ouverture", resultat_eur: null, rendement: null },
      { t: t - 7 * 36e5, prix: ref * 0.999, sens: "vente", strategie: "momentum", nature: "vente_complete", resultat_eur: "1.05", rendement: 0.0082 }] });
  }
  if (path.startsWith("/api/montecarlo/")) { // PATCH 23 : simulation DÉMO explicitement étiquetée (aucune donnée de marché)
    const tr = []; let g = 7;
    const rnd = () => { g = (g * 16807) % 2147483647; return g / 2147483647 - 0.5; };
    for (let k = 0; k < 40; k++) { let v = 0; const pts = []; for (let i = 0; i < 48; i++) { v += rnd() * 0.008; pts.push(+v.toFixed(5)); }
      tr.push({ issue: v > 0.03 ? "vert" : v < -0.02 ? "rouge" : "bleu", points: pts }); }
    const hz = (a, b) => ({ vert: a, rouge: b, bleu: +(1 - a - b).toFixed(3), barres: 1, ambigus: 0, variation_quantiles: {} });
    return Promise.resolve({ disponible: true, methode: "DÉMONSTRATION — données fictives", trajectoires: 2000, objectif_relatif: 0.056, stop_relatif: -0.024,
      horizons: { "15 min": hz(0, 0), "1 h": hz(0.001, 0.004), "4 h": hz(0.01, 0.05), "24 h": hz(0.08, 0.41), "7 j": hz(0.24, 0.74) }, traces: tr,
      limites: ["Mode démonstration : aucune donnée de marché."], informatif: true, calcule_a: new Date().toISOString() });
  }
  if (path.startsWith("/api/robot/piliers/")) return Promise.resolve(structuredClone(PIL));
  if (path.startsWith("/api/control/")) return Promise.resolve({ ok: false, reasons: ["mode démo : aucune commande n'est envoyée"] });
  if (path.startsWith("/api/compte/")) return Promise.reject(new Error("mode démo : aucun réglage de sécurité n'est modifié"));
  if (path === "/api/compte") return Promise.resolve({ active: false, codes_recuperation_restants: 0, identifiant_configure: true, duree_session_h: 12, inactivite_max_h: 2,
    appareils: [{ id: "demo000000000000", appareil: "iPhone · Safari", ip: "—", ouverte_ms: Date.now() - 3600e3, vue_ms: Date.now(), expire_ms: Date.now() + 7200e3, actuelle: true }] });
  if (path.startsWith("/api/export/fiscal")) return Promise.resolve({ total_prix_cession: 0, total_plus_values: 0, sous_seuil_305: true, avertissement: "Démo.", note_valorisation: "" });
  return Promise.resolve(structuredClone(data[path.split("?")[0]] ?? {}));
}
