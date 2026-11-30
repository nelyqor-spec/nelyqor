"""Correction complémentaire du PATCH 14 : sorties dynamiques (observation seulement)."""
from __future__ import annotations

from backend.execution.sortie_dynamique import Mesures, ObservateurSorties, SuiviDynamique

CALME = dict(pression=0.6, r10=0.001, r60=0.002, r300=0.01, sigma=0.005)
RETOURNEMENT = dict(pression=0.2, r10=-0.004, r60=-0.02, r300=-0.03, sigma=0.005, desequilibre=-0.5,
                    tendances={"3m": "baissière", "5m": "baissière"})


def test_repli_isole_ne_fait_jamais_vendre():
    s = SuiviDynamique(100.0, 97.0)
    s.evaluer(Mesures(103.0, **CALME))
    d = s.evaluer(Mesures(102.0, pression=0.55, r10=-0.002, r60=-0.001, r300=0.005, sigma=0.005))
    assert d.action in ("patienter", "conserver", "remonter_stop")
    d = s.evaluer(Mesures(101.5, **RETOURNEMENT))        # une seule seconde de retournement : pas de vente
    assert d.action != "vendre"


def test_retournement_confirme_vend_une_seule_fois_avant_le_stop():
    s = SuiviDynamique(100.0, 95.0)
    s.evaluer(Mesures(106.0, **CALME))
    actions = [s.evaluer(Mesures(103.0, **RETOURNEMENT), valeur_eur=4.0).action for _ in range(6)]
    assert "vendre" in actions and actions.index("vendre") >= 2       # confirmation de 3 s
    d = s.evaluer(Mesures(102.0, **RETOURNEMENT))
    assert d.action == "vendre" and "verrou" in d.raisons[0]          # aucune vente dupliquée


def test_stop_jamais_abaisse_et_jamais_au_dessus_du_prix():
    s = SuiviDynamique(100.0, 98.0)
    stops = []
    for px in (101, 103, 105, 104, 102, 100, 99):
        d = s.evaluer(Mesures(float(px), **CALME))
        if not stops or d.stop > stops[-1]:
            assert d.stop < px                  # un stop n'est jamais REMONTÉ au-dessus du prix
        stops.append(d.stop)
    assert stops == sorted(stops)
    assert stops[-1] >= 100.0 * 1.005          # gain de +5 % atteint : 50 % du gain verrouillé, au moins prix d'entrée + frais


def test_reduction_respecte_le_minimum_bitvavo():
    s = SuiviDynamique(100.0, 95.0)
    s.evaluer(Mesures(110.0, **CALME))
    trois = dict(RETOURNEMENT, desequilibre=None, tendances=None, r60=-0.001)   # score 3 : réduction possible, pas de vente
    acts = [s.evaluer(Mesures(108.0, **trois), valeur_eur=8.0, minimum_eur=5.0).action for _ in range(4)]
    assert "reduire" not in acts                                       # 4 € par moitié < 5 € : refus
    s2 = SuiviDynamique(100.0, 95.0)
    s2.evaluer(Mesures(110.0, **CALME))
    acts = [s2.evaluer(Mesures(108.0, **trois), valeur_eur=40.0, minimum_eur=5.0).action for _ in range(5)]
    assert acts.count("reduire") == 1


def test_observateur_toutes_positions_journal_et_comparaison():
    j: list = []
    ob = ObservateurSorties(j.append)
    pos = {"simulation|A-EUR": (100.0, 1.0, 95.0, "tendance"), "simulation|B-EUR": (10.0, 3.0, 9.0, "evenementiel")}
    ph = lambda bid, **k: {"bid": bid, "pression_acheteuse_30s": k.get("pression", 0.6), "var_10s": k.get("r10", 0.001),  # noqa: E731
                           "var_60s": k.get("r60", 0.002), "var_5min": k.get("r300", 0.01), "volatilite_1s": 0.0006,
                           "desequilibre_carnet": k.get("desequilibre"), "tendances": k.get("tendances")}
    ob.seconde(1000, pos, {"A-EUR": ph(106.0), "B-EUR": ph(10.1)})
    for t in range(2, 8):
        ob.seconde(t * 1000, pos, {"A-EUR": ph(103.0, **RETOURNEMENT), "B-EUR": ph(10.1)})
    assert set(ob.suivis) == set(pos)
    assert sum(1 for x in j if x["statut"] == "decision_vendre") == 1
    assert all(x["mode"] == "observation" and x["raisons"] for x in j)
    ob.seconde(9000, {"simulation|B-EUR": pos["simulation|B-EUR"]}, {"B-EUR": ph(10.1)})   # A clôturée par les règles actuelles
    e = ob.etat()
    assert e["comparaisons"] == 1 and e["dernieres"][0]["vente_dynamique_anticipee"] is True
    assert "aucune vente" in e["note"]


# ------------------------------------------------------------------ complément : réinvestissement, exposition, apprentissage
from backend.execution.sortie_dynamique import HORIZONS_S, Rachat, exposition  # noqa: E402

REPRISE = dict(pression=0.7, r10=0.002, r60=0.006, r300=-0.01, sigma=0.005, desequilibre=0.1)


def test_rachat_exige_stabilisation_retour_des_acheteurs_et_prix_sous_la_vente_moins_couts():
    r = Rachat(100.0, 0)
    assert not r.evaluer(Mesures(95.0, **REPRISE), 30)[0]           # trop tôt, creux tout neuf
    assert not r.evaluer(Mesures(94.0, **REPRISE), 100)[0]          # nouveau plus bas : pas de stabilisation
    ok, raisons = r.evaluer(Mesures(95.5, **REPRISE), 300)          # 200 s sans nouveau plus bas, +1,6 % depuis le creux
    assert ok and any("sous le prix de vente" in x for x in raisons)
    r2 = Rachat(100.0, 0, creux=97.0, creux_t=0)
    assert not r2.evaluer(Mesures(98.8, **REPRISE), 300)[0]         # 98,8 > 100 × (1 − 1,5 %) : rester en euros
    r3 = Rachat(100.0, 0, creux=90.0, creux_t=0)
    assert not r3.evaluer(Mesures(92.0, **dict(REPRISE, pression=0.4)), 300)[0]   # vendeurs encore dominants


def test_exposition_globale_recommande_sans_jamais_agir():
    baisse = {f"M{i}-EUR": {"var_5min": -0.02, "pression_acheteuse_30s": 0.3} for i in range(7)}
    hausse = {f"H{i}-EUR": {"var_5min": 0.01, "pression_acheteuse_30s": 0.6} for i in range(3)}
    assert exposition({**baisse, **hausse}, [0])["recommandation"].startswith("réduire")
    assert exposition(hausse, [4, 3])["recommandation"].startswith("réduire")
    assert exposition(hausse, [0, 1])["recommandation"].startswith("conditions favorables")


def test_fiche_apprentissage_apres_vente_et_rachat_observe():
    j: list = []
    ob = ObservateurSorties(j.append)
    pos = {"simulation|A-EUR": (100.0, 1.0, 95.0, "tendance")}
    ph = lambda bid, **k: {"bid": bid, "ask": bid * 1.001, "pression_acheteuse_30s": k.get("pression", 0.6),  # noqa: E731
                           "var_10s": k.get("r10", 0.001), "var_60s": k.get("r60", 0.002), "var_5min": k.get("r300", 0.01),
                           "volatilite_1s": 0.0006, "desequilibre_carnet": k.get("desequilibre"), "tendances": k.get("tendances")}
    ob.seconde(1000, pos, {"A-EUR": ph(106.0)})
    for t in range(2, 8):
        ob.seconde(t * 1000, pos, {"A-EUR": ph(103.0, **RETOURNEMENT)})
    assert ob.marches_surveillance() == ["A-EUR"]                    # surveillance renforcée après la vente
    t0 = 7
    for t in range(t0, t0 + 200):                                    # baisse jusqu'à 97 puis stabilisation
        ob.seconde(t * 1000, pos, {"A-EUR": ph(max(97.0, 103.0 - (t - t0) * 0.1))})
    for t in range(t0 + 200, t0 + 400):
        ob.seconde(t * 1000, pos, {"A-EUR": ph(98.5, **REPRISE)})
    assert any(x["statut"] == "decision_rachat" for x in j)
    for h in HORIZONS_S:                                             # évolution après 5 min … 24 h
        ob.seconde((t0 + h) * 1000, pos, {"A-EUR": ph(99.0)})
    ob.seconde((t0 + HORIZONS_S[-1] + 200) * 1000, pos, {"A-EUR": ph(99.0)})
    f = ob.apprentissage[-1]
    assert set(f["evolution"]) == {str(h) for h in HORIZONS_S}
    assert f["prix_rachat"] is not None and f["gain_quantite_cycle"] > 0
    assert f["faux_signal"] is False and f["perte_evitee_1h"] > 0
    assert any(x["statut"] == "fiche" for x in j) and all(x["mode"] == "observation" for x in j)
