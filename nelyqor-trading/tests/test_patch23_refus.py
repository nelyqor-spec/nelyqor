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


# ------------------------------------------------------------------ suivi expérimental des signaux refusés
from backend.analyse import refus_suivi as RS  # noqa: E402

M = 60_000


def _ent(mk="SOL-EUR", strat="momentum", bougie=1_000, ask=100.0, bid=99.9, reasons=None, accepted=False):
    return {"market": mk, "strategy": strat, "action": "attendre", "accepted": accepted, "bougie_ms": bougie,
            "prix_achat": ask, "prix_vente": bid, "risk": 30.0, "edge": -0.001, "confidence": 40.0,
            "indicateurs": {"t_statistique": 1.8, "seuil_t": 3.95, "esperance_nette": 0.002, "objectifs": "x"},
            "reasons": reasons or ["avantage net non démontré : t = 1.80 < seuil 3.95 (corrigé des tests multiples)"]}


def test_suivi_enregistre_une_fois_par_bougie_et_ignore_achats_et_absence_de_prix():
    et = RS.nouvel_etat()
    assert RS.enregistrer(et, 0, [_ent(), _ent(strat="-"), _ent(ask=None),
                                  {**_ent(mk="BTC-EUR"), "action": "acheter", "accepted": True}], 0.0025) == 1
    assert RS.enregistrer(et, M, [_ent()], 0.0025) == 0          # même bougie réévaluée la minute suivante
    assert RS.enregistrer(et, 60 * M, [_ent(bougie=2_000)], 0.0025) == 1
    s = et["signaux"][0]
    assert s["motif"] == "seuil_statistique" and s["raison"].startswith("avantage net non démontré")
    assert s["indicateurs"]["t_statistique"] == 1.8 and "objectifs" not in s["indicateurs"]
    assert s["prix_achat"] == 100.0 and s["strategie"] == "momentum"


def test_suivi_releve_les_horizons_sans_donnee_future_et_classe():
    et = RS.nouvel_etat()
    RS.enregistrer(et, 0, [_ent(ask=100.0)], 0.0025)
    RS.observer(et, 4 * M, {"SOL-EUR": 200.0})                  # avant 5 min : rien n'est relevé
    assert et["signaux"][0]["horizons"] == {}
    for minute, bid in ((5, 101.0), (15, 101.0), (30, 102.0), (60, 103.0), (240, 104.0)):
        RS.observer(et, minute * M, {"SOL-EUR": bid})
    s = et["signaux"][0]
    attendu = 104.0 * 0.999 * 0.9975 / (100.0 * 1.001 * 1.0025) - 1
    assert abs(s["horizons"]["240"]["net"] - attendu) < 1e-6 and s["horizons"]["240"]["releve_ms"] == 240 * M
    assert s["statut"] == "mauvais refus"          # PATCH 27 : jugé à 240 min (horizon unique fixé à l'avance)
    r = RS.resume(et)["par_motif"][0]
    assert r["motif"] == "seuil_statistique" and r["mauvais_refus"] == 1 and r["part_mauvais_refus"] == 1.0


def test_suivi_frais_compris_petite_hausse_reste_un_bon_refus():
    et = RS.nouvel_etat()
    RS.enregistrer(et, 0, [_ent(ask=100.0)], 0.0025)
    for minute in (5, 15, 30, 60, 240):
        RS.observer(et, minute * M, {"SOL-EUR": 100.5})          # +0,5 % brut < coûts aller-retour (~0,7 %)
    assert et["signaux"][0]["statut"] == "bon refus"


def test_suivi_horizon_releve_hors_delai_reste_non_observe():
    et = RS.nouvel_etat()
    RS.enregistrer(et, 0, [_ent()], 0.0025)
    RS.observer(et, 300 * M, {"SOL-EUR": 150.0})                 # moteur arrêté : tous les horizons dépassés
    s = et["signaux"][0]
    assert all(v["net"] is None for v in s["horizons"].values()) and s["statut"] == "non évaluable"


def test_suivi_stockage_borne_et_cumul_conserve(monkeypatch):
    monkeypatch.setattr(RS, "MAX_SIGNAUX", 5)
    et = RS.nouvel_etat()
    for i in range(12):
        RS.enregistrer(et, i * M, [_ent(bougie=i)], 0.0025)
    RS.observer(et, 11 * M + 300 * M, {"SOL-EUR": 99.0})
    assert len(et["signaux"]) <= 5 and RS.resume(et)["n_termines_cumul"] == 12


async def test_moteur_publie_le_seuil_effectif_et_le_suivi_sans_changer_les_decisions(tmp_path):
    from backend.core.clock import FakeClock
    from backend.strategies.cycle import seuil_tests_multiples
    from tests.test_resilience import make_engine

    clock = FakeClock(1_770_000_000_000)
    eng, db = make_engine(tmp_path, clock)
    from tests.test_maj_strategies import post_command
    post_command(eng, "p23", clock.now_ms(), "set_profile", {"profil": "agressif"})
    await eng.step()
    e = db.kv_get("robot_explication")
    s = e["seuil_statistique"]
    attendu = seuil_tests_multiples(len(eng.decider.strategies) * len(eng.states))
    # PATCH 25 : profils supprimés -> exigence minimale de la gestion automatique (2), jamais abaissée
    assert s["k_profil"] == 2.0 and abs(s["seuil_corrige"] - attendu) < 1e-3
    assert s["effectif"] == round(max(2.0, attendu), 3)
    suivi = db.kv_get("suivi_refus_simulation")
    assert suivi is not None and "resume" in suivi and suivi["resume"]["horizons_min"] == [5, 15, 30, 60, 240]
    clock.advance(5 * 60_000)
    await eng.step()                                           # second cycle : l'état du suivi est relu et prolongé
    assert db.kv_get("suivi_refus_simulation")["debut_ms"] == suivi["debut_ms"]


# ---------------------------------------------------------------- PATCH 27 : horizon de jugement unique
def test_p27_horizon_court_ne_remplace_jamais_l_horizon_de_jugement():
    """Défaut corrigé : avant, un signal dont 240 min n'était pas relevé était jugé à 60 ou 5 min."""
    et = RS.nouvel_etat()
    RS.enregistrer(et, 0, [_ent(ask=100.0)], 0.0025)
    for minute in (5, 15, 30, 60):
        RS.observer(et, minute * M, {"SOL-EUR": 110.0})          # forte hausse à court terme
    RS.observer(et, 400 * M, {"SOL-EUR": 110.0})                 # 240 min relevé hors délai
    s = et["signaux"][0]
    assert s["horizons"]["60"]["net"] > 0 and s["horizons"]["240"]["net"] is None
    assert s["statut"] == "non évaluable"
    r = RS.resume(et)
    m = r["par_motif"][0]
    assert m["mauvais_refus"] == 0 and m["bons_refus"] == 0 and m["non_evaluables"] == 1
    assert m["net_moyen_par_horizon"] == {}                      # un non évaluable n'alimente aucune moyenne
    assert r["horizon_jugement_min"] == 240 and r["par_strategie"][0]["cle"] == "momentum"


def test_p27_migration_v1_archive_les_cumuls_et_rejuge():
    v1 = {"version": 1, "debut_ms": 0, "cumul": {"seuil_statistique": {"libelle": "x", "n": 9, "manquees": 7,
                                                                       "bons_refus": 2, "non_observes": 0,
                                                                       "somme_net": {}, "n_net": {}}},
          "signaux": [{"cle": "a", "marche": "SOL-EUR", "strategie": "momentum", "ts": 0, "prix_achat": 100.0,
                       "frais": 0.0025, "motif": "seuil_statistique", "motif_libelle": "x", "raison": "r",
                       "statut": "opportunité potentiellement manquée",
                       "horizons": {"5": {"net": 0.05}, "240": {"net": None}}}]}
    et = RS.migrer(v1)
    assert et["version"] == 2 and et["cumul_v1_horizons_mixtes"]["fiable"] is False
    s = et["signaux"][0]
    assert s["statut"] == "non évaluable" and s["statut_v1"] == "opportunité potentiellement manquée"
    assert et["cumul"]["seuil_statistique"]["n"] == 1 and et["cumul"]["seuil_statistique"]["mauvais_refus"] == 0
    assert RS.migrer(et) is et and et["cumul"]["seuil_statistique"]["n"] == 1   # idempotent


def test_p27_nouvelle_occurrence_reliee_sans_heriter_du_jugement():
    et = RS.nouvel_etat()
    RS.enregistrer(et, 0, [_ent(ask=100.0, bougie=1)], 0.0025)
    RS.enregistrer(et, 30 * M, [_ent(ask=98.0, bougie=2)], 0.0025)
    a, b = et["signaux"]
    assert a["occurrence_precedente"] is None
    assert b["occurrence_precedente"]["ts"] == 0 and abs(b["occurrence_precedente"]["ecart_prix"] + 0.02) < 1e-9
    assert b["statut"] == "en cours"
