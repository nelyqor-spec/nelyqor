"""PATCH 23 — une succession de pertes « normales » une à une déclenche une réévaluation STATISTIQUE, sans jamais
modifier automatiquement une stratégie active."""
from __future__ import annotations

import math
import random

from backend.analyse import retour as R


def _row(i, ret, strat="momentum", annonce=0.004, sd=0.03):
    z = (ret - annonce) / sd
    cat = R.REUSSITE if ret > 0 else (R.NORMALE if z >= -2 else R.HYPOTHESE)
    return {"marche": "SOL-EUR", "strategie": strat, "entree_ms": i, "sortie_ms": i + 1, "resultat_net_eur": ret * 20,
            "rendement_net": ret, "esperance_annoncee": annonce, "ecart_type_annonce": sd, "z": z, "frais_part": 0.005,
            "raisons_sortie": [], "categorie": cat, "libelle": R.LIBELLES[cat], "erreur": cat in R.ERREURS}


def test_proba_serie_exacte():
    assert R.proba_serie(1, 0.5, 1) == 0.5
    assert abs(R.proba_serie(2, 0.5, 2) - 0.25) < 1e-12
    assert abs(R.proba_serie(3, 0.5, 2) - 3 / 8) < 1e-12           # PPx, xPP (PPP compté une fois)
    assert R.proba_serie(5, 0.0, 1) == 0.0 and R.proba_serie(5, 1.0, 5) == 1.0
    # contrôle Monte-Carlo
    rnd = random.Random(3)
    sim = sum(1 for _ in range(20000) if "LLLLL" in "".join("L" if rnd.random() < 0.6 else "G" for _ in range(40)))
    assert abs(R.proba_serie(40, 0.6, 5) - sim / 20000) < 0.015


def test_200_transactions_dont_155_pertes_normales_declenchent_la_reevaluation():
    rnd = random.Random(7)
    rows = [_row(i, -abs(rnd.gauss(0.012, 0.008))) for i in range(155)] + \
           [_row(155 + i, abs(rnd.gauss(0.01, 0.005))) for i in range(45)]
    rnd.shuffle(rows)
    for i, r in enumerate(rows):
        r["sortie_ms"] = i
    assert sum(r["categorie"] == R.NORMALE for r in rows) >= 150   # chacune prise seule : « normale »
    rv = R.reevaluation(rows)["par_strategie"][0]
    assert rv["n"] == 200 and rv["reevaluation_recommandee"]
    assert rv["esperance_realisee"] < 0 and rv["t"] <= -2 and rv["ecart_a_l_annonce_z"] <= -2
    assert abs(rv["frequence_gains"] - 45 / 200) < 1e-9
    assert rv["gain_moyen"] > 0 > rv["perte_moyenne"] and rv["frais_part_moyenne"] == 0.005
    assert "aucune modification automatique" in rv["statut"]


def test_strategie_rentable_ou_echantillon_court_sans_signalement():
    rnd = random.Random(1)
    bons = [_row(i, rnd.gauss(0.006, 0.01)) for i in range(120)]
    assert not R.reevaluation(bons)["par_strategie"][0]["reevaluation_recommandee"]
    court = [_row(i, -0.02) for i in range(5)]
    rv = R.reevaluation(court)["par_strategie"][0]
    assert not rv["reevaluation_recommandee"] and rv["statut"] == "échantillon insuffisant"


def test_serie_de_pertes_improbable_signalee():
    x = [0.01, -0.005] * 20 + [-0.004] * 12 + [0.01, -0.005] * 20      # espérance positive, série groupée
    rows = [_row(i, v, annonce=0.002, sd=0.01) for i, v in enumerate(x)]
    rv = R.reevaluation(rows)["par_strategie"][0]
    assert rv["plus_longue_serie_pertes"] >= 12 and rv["proba_serie_si_independantes"] < 0.05
    assert any("série de" in m for m in rv["motifs"])


def test_analyse_publie_la_reevaluation_et_la_lecon_sans_toucher_aux_strategies(monkeypatch):
    rows = [_row(i, -0.01 if i % 4 else 0.005) for i in range(60)]
    it = iter(rows)
    monkeypatch.setattr(R, "classify", lambda *a, **k: next(it))
    monkeypatch.setattr(R, "_decision", lambda db, t: None)
    monkeypatch.setattr(R, "_exit", lambda db, t: ([], None))
    out = R.analyse(None, [object()] * 60, limit=50)
    assert out["n"] == 50 and out["reevaluation"]["par_strategie"][0]["n"] == 60
    assert any("réévaluation statistique recommandée" in x for x in out["lecons"])
    assert "Aucune stratégie active n'est modifiée" in out["reevaluation"]["note"]
    assert math.isfinite(out["reevaluation"]["par_strategie"][0]["t"])
