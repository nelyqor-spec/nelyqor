"""PATCH 28 — cohérence des compteurs, prochaine analyse, refus de la garde distingués, rentabilité contrefactuelle."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from backend.analyse import contrefactuel as CF
from backend.analyse import refus_suivi as RS
from backend.analyse.explication import build
from backend.analyse.manquees import JournalManquees, classer_cause

RACINE = Path(__file__).resolve().parents[1]
T0 = 1_770_000_000_000 // 300_000 * 300_000
M5 = 300_000


# ---------------------------------------------------------------- 1. compteurs : cumul et fenêtre jamais mélangés
def _mouvement(j: JournalManquees, mk: str, t: int, resultat: str, raisons: list[str], hausse: bool) -> None:
    j.ouvrir({"sens": "hausse", "prix": 100.0, "market": mk, "ts_echange_ms": t}, {"resultat": resultat,
                                                                                   "raisons": raisons}, t)
    j.mettre_a_jour({mk: 103.0 if hausse else 100.1}, t + 61 * 60_000)


def test_hausses_manquees_coherentes_entre_total_et_detail():
    j = JournalManquees(capacite=5)                       # fenêtre volontairement petite
    t = T0
    for k in range(12):
        _mouvement(j, f"M{k}-EUR", t, "refus", ["avantage net non démontré : t = 1.2 < seuil 3.80"], k % 3 != 0)
        t += 2 * 3_600_000
    _mouvement(j, "A-EUR", t, "achat accepté", [], True)
    r = j.resume()
    detail = sum(c["hausses_reelles"] for c in r["par_cause"] if c["cause"] != "capture")
    assert r["manquees"] == detail == r["cumul"]["manquees"] == 8          # avant : 300 dernières vs cumul
    assert r["classees"] == sum(c["total"] for c in r["par_cause"]) == 13
    assert r["fenetre"]["classees"] == 5 and r["fenetre"]["capacite"] == 5   # périmètre distinct, annoncé
    assert r["fenetre"]["manquees"] <= r["manquees"]


# ---------------------------------------------------------------- 4. trois refus de la garde distingués
@pytest.mark.parametrize("raison,cause", [
    ("historique insuffisant (<250 bougies)", "garde_historique"),          # était classé « capital » (« insuffisant »)
    ("seulement 12 cycles complets passés (< 20) : pas d'estimation fiable", "garde_historique"),
    ("espérance nette du cycle complet négative ou nulle (-0.0021) après frais : refusé", "garde_esperance"),
    ("avantage net non démontré : t = 1.40 < seuil 3.80 (corrigé des tests multiples)", "garde_seuil"),
    ("montant sous le minimum Bitvavo (5 €)", "capital"),
    ("donnée périmée : carnet trop ancien", "donnees"),
])
def test_causes_de_refus(raison, cause):
    assert classer_cause("refus", [raison], None) == cause


def test_migration_reclasse_sans_rien_perdre():
    closes = [
        {"marche": "A-EUR", "t": T0, "prix": 1.0, "resultat": "refus", "cause": "capital", "issue": "hausse réelle",
         "manquee": True, "raisons": ["historique insuffisant (<250 bougies)"], "controles": {}},
        {"marche": "B-EUR", "t": T0, "prix": 1.0, "resultat": "refus", "cause": "garde", "issue": "fausse alerte",
         "manquee": False, "raisons": ["espérance nette du cycle complet négative ou nulle (-0.01) après frais"],
         "controles": {}},
    ]
    etat = {"version": 2, "ouvertes": {}, "closes": closes,
            "compteurs": {"capital": {"hausse réelle": 3}, "garde": {"fausse alerte": 5, "hausse réelle": 4}}}
    j = JournalManquees()
    assert j.restaurer(json.loads(json.dumps(etat)))
    total_avant = 3 + 5 + 4
    assert sum(sum(c.values()) for c in j.compteurs.values()) == total_avant        # rien perdu
    assert j.compteurs["capital"] == {"hausse réelle": 2}
    assert j.compteurs["garde_historique"] == {"hausse réelle": 1}
    assert j.compteurs["garde_esperance"] == {"fausse alerte": 1}
    assert j.compteurs["garde"] == {"fausse alerte": 4, "hausse réelle": 4}          # ancien détail non conservé
    assert [e["cause_avant_patch28"] for e in j.closes] == ["capital", "garde"]
    assert j.etat()["version"] == 3 and len(j.closes) == 2
    assert j.resume()["reclassement_patch28"]["entrees_reclassees"] == 2


# ---------------------------------------------------------------- 3 et 5. rentabilité contrefactuelle
def _barres(prix: list[tuple[float, float, float, float]], t0: int = T0) -> pd.DataFrame:
    idx = pd.Index(t0 + np.arange(len(prix), dtype=np.int64) * M5)
    return pd.DataFrame(prix, columns=["open", "high", "low", "close"], index=idx)


def test_contrefactuel_stop_touche_avant_le_plus_haut():
    # hausse à 110 dans la même bougie que la chute au stop : le stop est réputé touché d'abord (prudent)
    b = _barres([(100, 110, 94, 105)] + [(105, 106, 104, 105)] * 60)
    r = CF.simuler(100.0, T0 + 1000, b, stop=95.0, atr=2.0)
    s = r["sorties"]["horizon_240"]
    assert s["sortie"] == "stop" and s["net"] < -0.05 and r["occasion_rentable"] is False


def test_contrefactuel_couts_complets_et_horizon():
    b = _barres([(100, 100.2, 99.8, 100)] * 60)
    r = CF.simuler(100.0, T0, b, stop=90.0, atr=2.0)
    # prix inchangé : la perte = frais aller-retour + écart (vente) + glissement aller-retour
    attendu = 100 * (1 - 0.0005) * (1 - 0.001) * (1 - 0.0025) / (100 * 1.001 * 1.0025) - 1
    assert r["sorties"]["horizon_240"]["net"] == pytest.approx(attendu, abs=1e-6)
    assert r["sorties"]["horizon_60"]["sortie"] == "horizon"


def test_contrefactuel_non_evaluable_sans_bougies_ni_stop():
    b = _barres([(100, 101, 99, 100)] * 20)                      # 100 min seulement
    r = CF.simuler(100.0, T0, b, stop=95.0, atr=2.0)
    assert r["sorties"]["horizon_60"]["statut"] == "évalué"
    assert r["sorties"]["horizon_240"]["statut"] == "non évaluable" and r["occasion_rentable"] is None
    assert CF.simuler(100.0, T0, None, 95.0, 2.0)["statut"] == "non évaluable"
    assert CF.simuler(100.0, T0, b, None, None)["statut"] == "non évaluable"


def test_contrefactuel_stop_suiveur_jamais_abaisse():
    montee = [(100 + k, 101 + k, 99.5 + k, 100.5 + k) for k in range(20)]
    chute = [(119, 119, 109, 110)] + [(110, 110, 109, 110)] * 40
    r = CF.simuler(100.0, T0, _barres(montee + chute), stop=95.0, atr=2.0)
    sv, h = r["sorties"]["suiveur_240"], r["sorties"]["horizon_240"]
    assert sv["sortie"] == "stop" and sv["net"] > 0.10            # gain protégé par le suiveur relevé
    assert h["sortie"] == "horizon"


def test_quatorze_sur_vingt_six_compatible_avec_le_hasard():
    p = CF.p_binomiale(14, 26)
    assert p is not None and p > 0.5                              # 53,8 % : indiscernable de 50 %
    assert CF.p_binomiale(25, 26) < 0.001


def test_agregation_et_conclusion_prudente():
    lignes = [{"statut": "évalué", "sorties": {"horizon_240": {"net": 0.01, "sortie": "horizon"},
                                               "horizon_60": {"net": 0.0}, "suiveur_240": {"net": 0.0}}}] * 10
    a = CF.agreger(lignes)
    assert a["sorties"]["horizon_240"]["gagnants"] == 10 and "trop peu" in a["conclusion"]


def test_refus_suivi_contrefactuel_cumule_et_conserve():
    etat = RS.nouvel_etat()
    entree = {"market": "A-EUR", "strategy": "trend", "action": "attendre", "accepted": False, "bougie_ms": T0,
              "prix_achat": 100.0, "prix_vente": 99.9,
              "reasons": ["avantage net non démontré : t = 1.40 < seuil 3.80"]}
    RS.enregistrer(etat, T0, [entree], 0.0025, {"A-EUR": 2.0})
    s = etat["signaux"][0]
    assert s["stop_contrefactuel"] == pytest.approx(95.0)
    for h in RS.HORIZONS_MIN:
        RS.observer(etat, T0 + h * 60_000, {"A-EUR": 101.0})
    assert s["statut"] == RS.MAUVAIS
    b = _barres([(100, 100.5, 99.5, 100)] * 60)
    f = CF.Fournisseur(lambda m: b, lambda m: None)
    assert RS.contrefactuels(etat, f, T0 + 200 * 60_000) == 0          # trop tôt
    assert RS.contrefactuels(etat, f, T0 + 260 * 60_000) == 1
    assert RS.contrefactuels(etat, f, T0 + 300 * 60_000) == 0          # une seule fois
    syn = RS.resume(etat)["contrefactuel"]["par_motif"]
    seuil = next(x for x in syn if x["motif"] == "seuil_statistique")
    assert seuil["sorties"]["horizon_240"]["n"] == 1 and seuil["sorties"]["horizon_240"]["net_moyen"] < 0
    etat["signaux"] = []                                                            # bornage : le cumul reste
    assert RS.resume(etat)["contrefactuel"]["par_motif"][0]["n"] == 1


def test_manquees_contrefactuel_apres_240_min():
    j = JournalManquees()
    j.ouvrir({"sens": "hausse", "prix": 100.0, "market": "A-EUR", "ts_echange_ms": T0},
             {"resultat": "refus", "raisons": ["avantage net non démontré : t = 1 < seuil 3.8"]}, T0, atr=2.0)
    j.mettre_a_jour({"A-EUR": 103.0}, T0 + 61 * 60_000)
    b = _barres([(100, 100.5, 99.5, 100)] * 60)
    f = CF.Fournisseur(lambda m: b, lambda m: None)
    assert j.contrefactuels(f, T0 + 120 * 60_000) == 0
    assert j.contrefactuels(f, T0 + 255 * 60_000) == 1
    r = j.resume()
    # « hausse réelle » au contrôle de 60 min, mais l'achat contrefactuel à 240 min ne gagne rien
    assert r["manquees"] == 1
    assert r["contrefactuel"]["garde_toutes"]["sorties"]["horizon_240"]["gagnants"] == 0
    assert "garde_seuil" in r["contrefactuel"]["par_cause"]


# ---------------------------------------------------------------- 2. prochaine analyse
def _exp(now: int, cm: dict | None) -> dict:
    return build(now_ms=now, mode="simulation", etat="SIMULATION", profil=None, scanner=[], entrees=[], sorties=[],
                 equity=500.0, exposition=0.0, n_positions=0, filtres=[], decision_every_ms=60_000, suspendu=False,
                 cadence="glissante", cadence_mesuree=cm)["horaires"]


def test_prochaine_analyse_suit_la_cadence_mesuree():
    h = _exp(T0, {"n": 10, "intervalle_median_ms": 84_000, "intervalle_max_ms": 95_000, "cycles_en_retard": 0})
    assert h["prochaine_analyse_ms"] == T0 + 84_000 and h["retard_si_apres_ms"] == T0 + 180_000
    h = _exp(T0, None)
    assert h["prochaine_analyse_ms"] == T0 + 60_000                    # jamais plus tôt que 60 s


def test_affichage_prochaine_analyse_depassee():
    if not shutil.which("node"):
        pytest.skip("node indisponible")
    src = (RACINE / "frontend" / "app.js").read_text(encoding="utf-8")
    f = re.search(r"function prochaineAnalyse\(h, maintenant = Date\.now\(\)\) \{.*?\n\}", src, re.S)
    assert f
    js = f.group(0) + """
const h = {derniere_analyse_ms: 1000, prochaine_analyse_ms: 85000, retard_si_apres_ms: 181000};
console.log(JSON.stringify([prochaineAnalyse(h, 50000), prochaineAnalyse(h, 100000), prochaineAnalyse(h, 400000),
  prochaineAnalyse({}, 1)]));"""
    out = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)
    assert out[0].startswith("<span>vers ")
    assert "en cours" in out[1]                                           # dépassée mais dans la marge
    assert "en retard" in out[2] and "7 min" in out[2]                    # vrai retard affiché
    assert "non déterminable" in out[3]


async def test_cadence_mesuree_par_le_moteur(tmp_path):
    from backend.core.clock import FakeClock
    from tests.test_resilience import make_engine
    clock = FakeClock(1_770_000_000_000)
    eng, db = make_engine(tmp_path, clock)
    for _ in range(4):
        await eng.step()
        clock.advance(61_000)
    cm = eng.cadence_mesuree()
    assert cm["n"] >= 2 and cm["intervalle_median_ms"] >= 60_000 and cm["cycles_en_retard"] == 0
    h = db.kv_get("robot_explication")["horaires"]
    assert h["cadence_mesuree"]["n"] == cm["n"] or h["cadence_mesuree"]["n"] == cm["n"] - 1


class _Rest:
    def __init__(self, echec: bool = False) -> None:
        self.appels: list[tuple] = []
        self.echec = echec

    async def candles(self, m, interval, limit=1440, start=None, end=None):
        self.appels.append((m, interval, start, end))
        if self.echec:
            raise RuntimeError("indisponible")
        pas = 300_000 if interval == "5m" else 3_600_000
        if interval == "5m":
            return [[start + k * pas, "100", "100.5", "99.5", "100", "1"] for k in range(limit)]
        fin = end // pas * pas
        return [[fin - k * pas, "100", "101", "99", "100", "1"] for k in range(1, 17)]


async def test_refus_ancien_relu_sur_bougies_publiques():
    """Un refus enregistré AVANT le PATCH 28 (sans stop) et hors du tampon 5 min : ATR et bougies relus."""
    etat = RS.nouvel_etat()
    entree = {"market": "A-EUR", "strategy": "trend", "action": "attendre", "accepted": False, "bougie_ms": T0,
              "prix_achat": 100.0, "prix_vente": 99.9, "reasons": ["historique insuffisant (<250 bougies)"]}
    RS.enregistrer(etat, T0, [entree], 0.0025)                     # aucun ATR : comme les refus existants
    for h in RS.HORIZONS_MIN:
        RS.observer(etat, T0 + h * 60_000, {"A-EUR": 99.0})
    f = CF.Fournisseur(lambda m: None, lambda m: None)
    now = T0 + 3 * 86_400_000
    assert RS.contrefactuels(etat, f, now) == 0 and f.a_relire       # données demandées, rien d'inventé
    rest = _Rest()
    assert await f.relire(rest) == 2
    assert RS.contrefactuels(etat, f, now) == 1
    s = etat["signaux"][0]
    assert s["atr_relu"] and s["stop_contrefactuel"] == pytest.approx(100 - 2.5 * 2.0)
    assert s["contrefactuel"]["statut"] == "évalué"
    assert all(a[1] in ("5m", "1h") for a in rest.appels) and len(rest.appels) == 2


async def test_marche_illisible_declare_non_evaluable_apres_trois_echecs():
    etat = RS.nouvel_etat()
    entree = {"market": "Z-EUR", "strategy": "trend", "action": "attendre", "accepted": False, "bougie_ms": T0,
              "prix_achat": 1.0, "prix_vente": 0.99, "reasons": ["espérance nette négative"]}
    RS.enregistrer(etat, T0, [entree], 0.0025)
    for h in RS.HORIZONS_MIN:
        RS.observer(etat, T0 + h * 60_000, {"Z-EUR": 1.0})
    f = CF.Fournisseur(lambda m: None, lambda m: None)
    now = T0 + 86_400_000
    for _ in range(3):
        assert RS.contrefactuels(etat, f, now) == 0
        await f.relire(_Rest(echec=True))
    assert RS.contrefactuels(etat, f, now) == 1
    assert etat["signaux"][0]["contrefactuel"]["statut"] == "non évaluable"
