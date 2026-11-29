"""Explication lisible d'un cycle de décision : ce que le robot analyse, ce qu'il a détecté, ce qu'il a fait et pourquoi.

Construite par le moteur à chaque cycle, à partir des propositions réellement évaluées (aucune donnée inventée), puis
publiée dans la copie d'affichage (clé `robot_explication`). Les motifs de refus sont regroupés par catégorie à
partir du texte exact des raisons, qui reste affiché tel quel.
"""
from __future__ import annotations

from collections import Counter
from typing import Any

HOUR_MS = 3_600_000

# (motif, libellé) — premier motif dont un fragment figure dans la raison (minuscules)
MOTIFS: list[tuple[str, str, tuple[str, ...]]] = [
    ("profil", "Refusé par le profil choisi", ("profil ",)),
    ("filtre", "Refusé par un filtre validé", ("filtre validé",)),
    ("esperance_negative", "Espérance nette négative après frais", ("espérance nette négative",)),
    ("trop_incertaine", "Espérance positive mais trop incertaine", ("trop incertaine",)),
    ("historique_insuffisant", "Pas assez de signaux passés pour une estimation fiable",
     ("signaux passés indépendants", "historique insuffisant")),
    ("avantage_insuffisant", "Gain attendu insuffisant après frais, écart de prix et incertitude",
     ("espérance nette prudente",)),
    ("risque_trop_eleve", "Le risque l'emporte sur le gain attendu", ("log-croissance", "j(f)")),
    ("renforcement_perdant", "Pas de renfort d'une position perdante", ("renforcement",)),
    ("attendre_mieux", "Attendre ou un ordre limité est préférable", ("comparateur",)),
    ("montant_minimum", "Montant sous le minimum de Bitvavo", ("minimum bitvavo", "minimum")),
    ("tresorerie", "Trésorerie ou réserve insuffisante", ("disponible", "réserve", "insufficient balance")),
    ("limites", "Bornes de sécurité (exposition, taille, ordres actifs)",
     ("exposition", "plafond", "max_", "ordres d'entrée actifs", "position max")),
    ("donnees", "Données de marché trop anciennes ou incohérentes", ("donnée", "fraîch", "websocket", "âge")),
    ("etat_robot", "Robot en pause, arrêt d'urgence ou incident", ("pause", "urgence", "incident", "réconciliation",
                                                                    "état")),
]
AUTRE = ("autre", "Autre motif")


def motif(raison: str) -> tuple[str, str]:
    r = raison.lower()
    for code, lib, frags in MOTIFS:
        if any(f in r for f in frags):
            return code, lib
    return AUTRE


def _main_motif(reasons: list[str]) -> tuple[str, str]:
    for r in reversed(reasons):  # la dernière raison est celle qui a tranché
        m = motif(r)
        if m != AUTRE:
            return m
    return motif(reasons[-1]) if reasons else AUTRE


def niveau(x: float | None, bas: float, haut: float) -> str:
    if x is None:
        return "indéterminé"
    return "faible" if x < bas else "modéré" if x < haut else "élevé"


def build(*, now_ms: int, mode: str, etat: str, profil: dict[str, Any] | None, scanner: list[dict[str, Any]],
          entrees: list[dict[str, Any]], sorties: list[dict[str, Any]], equity: float, exposition: float,
          n_positions: int, filtres: list[str], decision_every_ms: int, suspendu: bool) -> dict[str, Any]:
    """`entrees` : une ligne par proposition d'entrée évaluée {market, strategy, action, accepted, reasons, risk, edge,
    confidence} ; `sorties` : une ligne par position examinée {market, strategy, action, accepted, reasons}."""
    surveilles = [r["market"] for r in scanner]
    eligibles = [r for r in scanner if r.get("eligible")]
    analyses = [r["market"] for r in eligibles if r.get("propositions")]
    non_elig: Counter[str] = Counter()
    for r in scanner:
        if not r.get("eligible"):
            for x in (r.get("reasons") or ["non éligible"])[:1]:
                non_elig[str(x)[:80]] += 1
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
            par_motif[code] += 1
            libelles[code] = lib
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
    nxt = now_ms + decision_every_ms
    bougie = (now_ms // HOUR_MS + 1) * HOUR_MS
    return {
        "ts": now_ms, "mode": mode, "etat": etat, "profil": profil, "filtres_actifs": filtres,
        "surveilles": len(surveilles), "eligibles": len(eligibles),
        "analyses": analyses, "non_eligibles": [{"raison": k, "n": n} for k, n in non_elig.most_common(5)],
        "opportunites": opportunites[:40], "n_signaux": len(signaux), "n_achats": len(achats),
        "refus_par_motif": [{"motif": k, "libelle": libelles[k], "n": n} for k, n in par_motif.most_common()],
        "n_refuses": len(refuses), "ventes": ventes[:20], "conservees": garde[:20], "pourquoi": pourquoi,
        "risque": risque,
        "horaires": {
            "derniere_analyse_ms": now_ms,
            "prochaine_analyse_ms": None if suspendu else nxt,
            "prochaine_analyse_note": ("suspendue (disque presque plein)" if suspendu else
                                       "cycle de décision toutes les 60 s environ, tant que le moteur tourne"),
            "prochaine_bougie_ms": bougie,
            "prochaine_bougie_note": "les signaux des stratégies changent surtout à la clôture de chaque bougie horaire",
        },
    }
