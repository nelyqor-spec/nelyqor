"""Explication lisible d'un cycle de décision : ce que le robot analyse, ce qu'il a détecté, ce qu'il a fait et pourquoi.

Construite par le moteur à chaque cycle, à partir des propositions réellement évaluées (aucune donnée inventée), puis
publiée dans la copie d'affichage (clé `robot_explication`). Les motifs de refus sont regroupés par catégorie à
partir du texte exact des raisons, qui reste affiché tel quel.
"""
from __future__ import annotations

from collections import Counter
from typing import Any

HOUR_MS = 3_600_000

# (motif, libellé, fragments) — PATCH 23 : TOUS les textes de refus produits par le moteur actuel (Patchs 15 à 21) ont
# leur catégorie ; l'ordre compte (premier motif dont un fragment figure dans la raison, en minuscules). Un texte qui
# n'est reconnu par aucune catégorie n'est plus résumé par « Autre motif » : son texte réel est affiché.
MOTIFS: list[tuple[str, str, tuple[str, ...]]] = [
    ("etat_robot", "Robot en pause, arrêt d'urgence, incident ou analyse en échec",
     ("pause", "urgence", "incident", "réconciliation", "gestion de la position en échec", "analyse impossible",
      "résoudre d'abord")),
    ("donnees", "Données de marché en retard ou incohérentes",
     ("donnée", "fraîch", "websocket", "bougies horaires en retard", "âge du carnet", "prix indisponible",
      "equity inconnue")),
    ("profil", "Refusé par le profil choisi (régime baissier ou risque au-delà du profil)", ("profil ",)),
    ("filtre", "Refusé par un filtre validé ou expérimental", ("filtre validé", "filtre expérimental")),
    ("non_renouvele", "Signal non renouvelé depuis le dernier achat de cette stratégie", ("non renouvelée",)),
    # PATCH 29 : signal resté vrai trop longtemps (l'espérance mesurée porte sur une entrée à son apparition)
    ("signal_obsolete", "Signal obsolète : achat trop tardif", ("signal obsolète",)),
    ("historique_insuffisant", "Historique insuffisant pour une estimation fiable (moins de 20 cycles)",
     ("cycles complets passés", "signaux passés indépendants", "historique insuffisant")),
    ("rentabilite", "Rentabilité insuffisante : espérance nette négative ou nulle après frais",
     ("espérance nette du cycle complet négative", "espérance nette négative")),
    ("seuil_statistique", "Seuil statistique non atteint : avantage net non démontré (t sous le seuil corrigé)",
     ("avantage net non démontré", "trop incertaine", "espérance nette prudente")),
    ("regime", "Régime de marché défavorable ou inconnu", ("régime défavorable", "régime inconnu", "régime baissier")),
    ("renforcement_perdant", "Pas de renfort d'une position perdante", ("renforcement",)),
    ("risque", "Risque trop élevé : perte au stop au-delà du budget, ou rester en euros est préférable",
     ("budget de risque", "perte estimée au stop", "non situé sous le prix", "log-croissance", "j(f)",
      "préfère rester en euros", "invariant", "anomalie", "cotation récente")),
    ("frais_execution", "Frais et écart de prix : attendre ou un ordre limité est préférable", ("comparateur",)),
    ("montant_minimum", "Montant sous le minimum de Bitvavo ou sous le minimum protégeable",
     ("minimum bitvavo", "minimum protégeable", "minimum d'ordre")),
    # (placé avant « exposition » : « ... ; plafond dur le plus bas » reste un refus de montant minimum)
    ("exposition", "Exposition ou bornes de sécurité atteintes (taille, plafonds, ordres actifs)",
     ("exposition", "plafond", "max_", "ordres d'entrée actifs", "position max", "ordres d'achat simultanés",
      "montant max par ordre", "limite par position", "part autorisée")),
    ("tresorerie", "Trésorerie ou réserve insuffisante", ("disponible", "réserve", "insufficient balance",
                                                          "capital investissable", "fonds insuffisants")),
    ("liquidite", "Liquidité ou profondeur du carnet insuffisante", ("liquidité", "profondeur", "spread")),
    ("frais", "Frais trop élevés par rapport au gain attendu", ("frais",)),
]
# raisons purement INFORMATIVES (ajustement d'un achat accepté) : jamais retenues comme motif de refus
# PATCH 29 : un refus de l'exploration contrôlée (« exploration : … ») n'est jamais le motif du refus principal
INFORMATIF = ("montant réduit", "conditions d'entrée réunies", "risque élevé mais espérance positive", "porté au",
              "exploration :")
AUTRE = ("autre", "Autre condition")


def motif(raison: str) -> tuple[str, str]:
    r = raison.lower()
    for code, lib, frags in MOTIFS:
        if any(f in r for f in frags):
            return code, lib
    return AUTRE


def _main_motif(reasons: list[str]) -> tuple[str, str]:
    """Motif qui a TRANCHÉ : la dernière raison non informative. Si aucune catégorie ne la reconnaît, son texte réel
    est le libellé (jamais un « Autre motif » muet)."""
    utiles = [r for r in reasons if not any(f in r.lower() for f in INFORMATIF)] or list(reasons)
    for r in reversed(utiles):
        m = motif(r)
        if m != AUTRE:
            return m
    if utiles:
        return "autre", f"Autre condition : {utiles[-1][:110]}"
    return "autre", "Autre condition (aucune raison publiée)"


# PATCH 23 — pourquoi un marché surveillé n'est PAS éligible (backend/market_data/universe.py et runner)
CAUSES_NON_ELIGIBLE: list[tuple[str, str, tuple[str, ...]]] = [
    ("devise", "Cotation hors euro", ("devise de cotation",)),
    ("statut", "Marché suspendu ou non négociable", ("statut ",)),
    ("liquidite", "Volume sur 24 h sous le minimum", ("liquidité insuffisante",)),
    ("ecart", "Écart achat/vente au-delà du maximum", ("spread ",)),
    ("carnet", "Carnet d'ordres indisponible ou croisé", ("carnet indisponible", "carnet croisé")),
    ("donnees", "Données périmées, horodatage incohérent ou bougies en retard",
     ("donnée périmée", "horodatage", "bougies horaires en retard")),
    ("flux", "Flux WebSocket désynchronisé", ("flux websocket",)),
    ("anomalie", "Anomalie ou suspicion de manipulation", ("anomalie",)),
    ("echec", "Analyse ou gestion de position en échec ce cycle", ("en échec", "analyse impossible")),
]


def cause_non_eligible(raison: str) -> tuple[str, str]:
    r = raison.lower()
    for code, lib, frags in CAUSES_NON_ELIGIBLE:
        if any(f in r for f in frags):
            return code, lib
    return "autre", f"Autre : {raison[:80]}"


def niveau(x: float | None, bas: float, haut: float) -> str:
    if x is None:
        return "indéterminé"
    return "faible" if x < bas else "modéré" if x < haut else "élevé"


def build(*, now_ms: int, mode: str, etat: str, profil: dict[str, Any] | None, scanner: list[dict[str, Any]],
          entrees: list[dict[str, Any]], sorties: list[dict[str, Any]], equity: float, exposition: float,
          n_positions: int, filtres: list[str], decision_every_ms: int, suspendu: bool,
          cadence: str = "horaire", pas_ms: int = 300_000,
          cadence_mesuree: dict[str, Any] | None = None) -> dict[str, Any]:
    """`entrees` : une ligne par proposition d'entrée évaluée {market, strategy, action, accepted, reasons, risk, edge,
    confidence} ; `sorties` : une ligne par position examinée {market, strategy, action, accepted, reasons}."""
    surveilles = [r["market"] for r in scanner]
    eligibles = [r for r in scanner if r.get("eligible")]
    analyses = [r["market"] for r in eligibles if r.get("propositions")]
    non_elig: Counter[str] = Counter()
    principale: Counter[str] = Counter()     # cause PRINCIPALE (première raison) : la somme = nombre de non éligibles
    toutes: Counter[str] = Counter()         # toutes les causes (un marché peut en cumuler plusieurs)
    lib_causes: dict[str, str] = {}
    for r in scanner:
        if not r.get("eligible"):
            raisons = [str(x) for x in (r.get("reasons") or ["non éligible"])]
            non_elig[raisons[0][:80]] += 1
            vus = set()
            for i, x in enumerate(raisons):
                c, lib = cause_non_eligible(x)
                lib_causes[c] = lib
                if i == 0:
                    principale[c] += 1
                if c not in vus:
                    toutes[c] += 1
                    vus.add(c)
    signaux = [e for e in entrees if e.get("strategy") not in (None, "-")]
    achats = [e for e in signaux if e.get("action") == "acheter" and e.get("accepted")]
    refuses = [e for e in signaux if not (e.get("action") == "acheter" and e.get("accepted"))]
    par_motif: Counter[str] = Counter()
    libelles: dict[str, str] = {}
    opportunites = []
    for e in signaux:
        ok = e.get("action") == "acheter" and e.get("accepted")
        code, lib = ("achete", "Achat exécuté") if ok else _main_motif(list(e.get("reasons") or []))
        if not ok:
            cle = code if code != "autre" else f"autre:{lib[:60]}"   # chaque condition non classée reste distincte
            par_motif[cle] += 1
            libelles[cle] = lib
        opportunites.append({"marche": e["market"], "strategie": e["strategy"], "statut": "achetée" if ok else "refusée",
                             "motif": code, "motif_libelle": lib, "raisons": list(e.get("reasons") or [])[-4:],
                             "risque": e.get("risk"), "avantage_prudent": e.get("edge"),
                             "confiance": e.get("confidence"), "objectifs": e.get("objectifs")})
    opportunites.sort(key=lambda o: (o["statut"] != "achetée", -(o["avantage_prudent"] or -1e9)))
    ventes = [s for s in sorties if s.get("action") == "vendre"]
    garde = [s for s in sorties if s.get("action") != "vendre"]
    # --------------------------------------------------- pourquoi le robot agit / attend
    pourquoi: list[str] = []
    if suspendu:
        pourquoi.append("Disque presque plein : décisions suspendues, positions et protections maintenues.")
    if etat not in ("SIMULATION", "REEL_AUTORISE"):
        pourquoi.append(f"État du robot : {etat}. Les nouvelles entrées sont bloquées ; les positions restent gérées.")
    for a in achats:
        pourquoi.append(f"Achat {a['market']} ({a['strategy']}) : signal confirmé, gain attendu positif après frais "
                        "et incertitude, toutes les bornes de sécurité respectées.")
    for v in ventes:
        pourquoi.append(f"Vente {v['market']} : {'; '.join(v.get('reasons') or [])[:160]}"
                        + ("" if v.get("accepted", True) else " (refusée, position toujours protégée)"))
    if not achats and not ventes:
        if not eligibles:
            pourquoi.append("Aucun marché éligible en ce moment (liquidité, écart de prix ou données insuffisantes).")
        elif not signaux:
            pourquoi.append(f"Aucune stratégie n'a émis de signal d'achat sur les {len(analyses)} crypto(s) analysée(s) : "
                            "le robot reste inactif plutôt que de forcer une transaction.")
        else:
            top = par_motif.most_common(1)[0][0] if par_motif else None
            pourquoi.append(f"{len(signaux)} signal(aux) détecté(s), tous refusés"
                            + (f" — motif principal : {libelles.get(top, top)}" if top else "")
                            + ". Attendre est l'option par défaut tant que le gain net n'est pas démontré.")
    if garde:
        pourquoi.append(f"{len(garde)} position(s) conservée(s) : thèse intacte, stop chez l'échange maintenu.")
    # --------------------------------------------------- risque estimé
    risques = [float(e["risk"]) for e in signaux if e.get("risk") is not None]
    expo = exposition / equity if equity > 0 else None
    risque = {
        "exposition_part": round(expo, 4) if expo is not None else None,
        "exposition_niveau": niveau(expo, 0.3, 0.6),
        "positions": n_positions,
        "risque_signaux_moyen": round(sum(risques) / len(risques), 1) if risques else None,
        "risque_signaux_niveau": niveau(sum(risques) / len(risques) if risques else None, 35, 60),
        "note": "score de risque expérimental (0-100), non calibré : ce n'est pas une probabilité de perte",
    }
    # PATCH 28 : la prochaine analyse est annoncée avec l'intervalle RÉEL mesuré entre les débuts de cycles (le cycle
    # suivant ne démarre qu'après la relecture des bougies et la gestion des positions), jamais plus tôt que 60 s.
    # Avant : début du cycle + 60 s, publié à la FIN du cycle et arrondi à la minute -> l'heure semblait dépassée.
    cm = cadence_mesuree or {}
    attendu = max(decision_every_ms, int(cm.get("intervalle_median_ms") or 0))
    nxt = now_ms + attendu
    # PATCH 23 (refonte) : en cadence glissante, la prochaine bougie qui peut changer une décision est la prochaine
    # bougie 5 min clôturée (toutes les 5 min, pour chaque marché), plus la seule bougie horaire de HH:00
    glissante = cadence == "glissante"
    bougie = (now_ms // pas_ms + 1) * pas_ms if glissante else (now_ms // HOUR_MS + 1) * HOUR_MS
    serie = [r.get("serie_decision") for r in scanner if r.get("serie_decision")]
    return {
        "ts": now_ms, "mode": mode, "etat": etat, "profil": profil, "filtres_actifs": filtres,
        "surveilles": len(surveilles), "eligibles": len(eligibles),
        "analyses": analyses, "non_eligibles": [{"raison": k, "n": n} for k, n in non_elig.most_common(5)],
        "non_eligibles_par_cause": [{"cause": k, "libelle": lib_causes[k], "n": n, "n_toutes_causes": toutes[k]}
                                    for k, n in principale.most_common()],
        "n_non_eligibles": sum(principale.values()),
        "opportunites": opportunites[:40], "n_signaux": len(signaux), "n_achats": len(achats),
        "refus_par_motif": [{"motif": k, "libelle": libelles[k], "n": n} for k, n in par_motif.most_common()],
        "n_refuses": len(refuses), "ventes": ventes[:20], "conservees": garde[:20], "pourquoi": pourquoi,
        "risque": risque,
        "horaires": {
            "derniere_analyse_ms": now_ms,
            "prochaine_analyse_ms": None if suspendu else nxt,
            "intervalle_attendu_ms": attendu,
            "retard_si_apres_ms": None if suspendu else now_ms + max(3 * decision_every_ms, 2 * attendu),
            "cadence_mesuree": cm or None,
            "prochaine_analyse_note": ("suspendue (disque presque plein)" if suspendu else
                                       "cycle de décision toutes les 60 s au moins (intervalle réel mesuré"
                                       + (f" : {round(cm['intervalle_median_ms'] / 1000)} s en médiane"
                                          if cm.get("intervalle_median_ms") else "") + ")"),
            "prochaine_bougie_ms": bougie,
            "prochaine_bougie_libelle": "Prochaine bougie 5 min" if glissante else "Prochaine bougie horaire",
            "prochaine_bougie_note": (
                "décision continue : à chaque bougie 5 min clôturée, chaque marché est réévalué sur une bougie d'une "
                "heure glissante qui se termine à cette minute (plus d'attente de l'heure pleine)" if glissante else
                "les signaux des stratégies changent surtout à la clôture de chaque bougie horaire"),
            "cadence": cadence,
            "marches_series_glissantes": serie.count("glissante"),
            "marches_series_horaires": serie.count("horaire"),
        },
    }
