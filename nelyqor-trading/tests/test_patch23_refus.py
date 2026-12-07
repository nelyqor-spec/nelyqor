"""PATCH 23 — les refus ne sont plus regroupés sous « Autre motif » ; causes de non-éligibilité détaillées."""
from __future__ import annotations

import pytest

from backend.analyse import explication as X

# textes EXACTS produits par le moteur actuel (decision.py, sizing.py, guardian.py, runner.py), avec valeurs d'exemple
RAISONS = [
    ("configuration non renouvelée depuis le dernier achat de cette stratégie : rachat refusé", "non_renouvele"),
    ("seulement 12 cycles complets passés (< 20) : pas d'estimation fiable", "historique_insuffisant"),
    ("espérance nette du cycle complet négative ou nulle (-0.0021) après frais : refusé", "rentabilite"),
    ("avantage net non démontré : t = 1.84 < seuil 3.95 (corrigé des tests multiples)", "seuil_statistique"),
    ("profil Agressif : entrée refusée en régime baissier", "profil"),
    ("profil Prudent : risque 61/100 > 40 : entrée refusée", "profil"),
    ("régime défavorable : pas de nouvelle entrée", "regime"),
    ("régime inconnu : pas de nouvelle entrée", "regime"),
    ("renforcement d'une position perdante : refusé sans thèse indépendante validée", "renforcement_perdant"),
    ("l'objectif log-croissance/CVaR préfère rester en euros (J(f) <= 0)", "risque"),
    ("minimum 5.01 € au-dessus du budget de risque 3.20 € (plafond de risque, ½ Kelly, objectif J > 0) : achat refusé,"
     " aucun arrondi vers le haut", "risque"),
    ("perte estimée au stop 1.42 € (frais et glissement compris) > budget de perte 0.90 € : achat refusé", "risque"),
    ("stop visé 101.2 non situé sous le prix d'entrée 100.5 : achat refusé", "risque"),
    ("comparateur : attendre (meilleure borne basse)", "frais_execution"),
    ("montant 3.10 < minimum Bitvavo 5 : refusé (pas d'arrondi vers le haut)", "montant_minimum"),
    ("montant 4.80 < minimum protégeable 5.21 € (achat minimum 5 € ET stop de protection valide : quantité × stop ≥ 5 €"
     " après glissement et arrondis) : achat refusé ; plafond dur le plus bas 4.80 €", "montant_minimum"),
    ("sous le minimum Bitvavo", "montant_minimum"),
    ("capital investissable 3.00 EUR < minimum d'ordre 5.00 EUR", "montant_minimum"),
    ("dépasse l'exposition totale", "exposition"),
    ("dépasse la limite par position", "exposition"),
    ("dépasse le montant max par ordre", "exposition"),
    ("trop d'ordres d'achat simultanés (3 actifs, max 3)", "exposition"),
    ("fonds insuffisants", "tresorerie"),
    ("spread trop large ou inconnu (84.0)", "liquidite"),
    ("suspicion d'anomalie/manipulation importante", "risque"),
    ("filtre validé tendance_4h : entrée refusée", "filtre"),
    ("filtre expérimental des baleines : distribution sur 1 h (solde -12000 €, 4 ordres) : achat refusé (simulation)",
     "filtre"),
    ("gestion de la position en échec ce cycle : aucun achat sur ce marché", "etat_robot"),
    ("bougies horaires en retard (relecture en cours) : aucune décision", "donnees"),
    ("flux WebSocket : désynchronisé", "donnees"),
    ("prix indisponible : pas de décision", "donnees"),
]


@pytest.mark.parametrize(("texte", "attendu"), RAISONS)
def test_chaque_raison_du_moteur_a_sa_categorie(texte, attendu):
    assert X.motif(texte)[0] == attendu


def test_aucune_raison_connue_ne_tombe_en_autre():
    assert all(X.motif(t)[0] != "autre" for t, _ in RAISONS)


def test_raisons_informatives_jamais_retenues_comme_motif():
    raisons = ["conditions d'entrée réunies", "risque 52/100 > 45 : montant réduit par le plafond",
               "avantage net non démontré : t = 2.10 < seuil 3.95 (corrigé des tests multiples)"]
    assert X._main_motif(raisons)[0] == "seuil_statistique"
    raisons = ["montant 4.20 porté au minimum Bitvavo 5.00 : plafonds durs, perte de stress et budget de risque respectés",
               "dépasse l'exposition totale"]
    assert X._main_motif(raisons)[0] == "exposition"


def test_texte_inconnu_affiche_tel_quel():
    code, lib = X._main_motif(["condition totalement nouvelle XYZ"])
    assert code == "autre" and "condition totalement nouvelle XYZ" in lib and lib != "Autre motif"


def _build(scanner, entrees):
    return X.build(now_ms=1_000, mode="simulation", etat="RUNNING", profil=None, scanner=scanner, entrees=entrees,
                   sorties=[], equity=500.0, exposition=0.0, n_positions=0, filtres=[], decision_every_ms=60_000,
                   suspendu=False)


def test_refus_par_motif_et_non_eligibles_par_cause():
    scanner = [
        {"market": "A-EUR", "eligible": True, "propositions": 1},
        {"market": "B-EUR", "eligible": True, "propositions": 1},
        {"market": "C-EUR", "eligible": False, "reasons": ["liquidité insuffisante (12000 € < 50000 €)"]},
        {"market": "D-EUR", "eligible": False, "reasons": ["spread 95 bps", "liquidité insuffisante (1 €)"]},
        {"market": "E-EUR", "eligible": False, "reasons": ["donnée périmée (130 s)"]},
        {"market": "F-EUR", "eligible": False, "reasons": ["inédit"]},
    ]
    entrees = [
        {"market": "A-EUR", "strategy": "momentum", "action": "conserver", "accepted": False,
         "reasons": ["avantage net non démontré : t = 1.2 < seuil 3.95 (corrigé des tests multiples)"]},
        {"market": "B-EUR", "strategy": "breakout", "action": "conserver", "accepted": False,
         "reasons": ["seulement 4 cycles complets passés (< 20) : pas d'estimation fiable"]},
    ]
    exp = _build(scanner, entrees)
    codes = {m.get("motif") or m.get("code") for m in exp["refus_par_motif"]}
    assert {"seuil_statistique", "historique_insuffisant"} <= codes
    assert not any(str(c).startswith("autre") for c in codes)
    causes = {c["cause"]: c for c in exp["non_eligibles_par_cause"]}
    assert causes["liquidite"]["n"] == 1 and causes["liquidite"]["n_toutes_causes"] == 2
    assert causes["ecart"]["n"] == 1 and causes["donnees"]["n"] == 1
    assert sum(c["n"] for c in exp["non_eligibles_par_cause"]) == exp["n_non_eligibles"] == 4
    assert "inédit" in causes["autre"]["libelle"]
