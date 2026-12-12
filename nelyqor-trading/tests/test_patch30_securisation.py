"""PATCH 30 — sécurisation dynamique des bénéfices : moteur pur, banc causal de l'étude, scénarios demandés.

Les séries de prix sont CONSTRUITES À LA MAIN (tests), jamais présentées comme des données de marché."""
from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from backend.execution import securisation as SG
from backend.research import sorties_patch30 as SP

R = SG.Regles(methode="paliers", activation=0.02, frais=0.0025, glissement=0.001, ecart_min=0.001)


def suivre(prix: list[float], r: SG.Regles = R, entree: float = 100.0, stop: float = 95.0, **kw):
    etat, seuils = None, []
    for i, p in enumerate(prix):
        etat, seuil, _ = SG.mettre_a_jour(etat, entree=entree, stop_initial=stop, prix=p, now_ms=i * 1000, r=r, **kw)
        seuils.append(seuil)
    return etat, seuils


# ------------------------------------------------------------------ moteur pur
def test_hausse_continue_de_2_a_20_pourcent_le_seuil_suit_les_paliers():
    prix = [100 * (1 + g / 100) for g in range(0, 21)]
    etat, seuils = suivre(prix)
    assert seuils[1] is None                                   # +1 % : pas encore activé
    assert etat["active"] and etat["gain_max_brut"] == pytest.approx(0.20)
    # +6 % -> +5 % ; +10 % -> +9 % ; +20 % -> +19 % (tableau du propriétaire), au plus le prix − marge
    assert seuils[6] == pytest.approx(105.0, rel=1e-6)
    assert seuils[10] == pytest.approx(109.0, rel=1e-6)
    assert seuils[20] == pytest.approx(119.0, rel=1e-6)


def test_la_protection_ne_redescend_jamais():
    prix = [100, 103, 106, 104, 101, 99, 105, 102]
    _, seuils = suivre(prix)
    vus = [s for s in seuils if s is not None]
    assert vus == sorted(vus)                                   # monotone croissant
    assert max(vus) == pytest.approx(105.0, rel=1e-6)


def test_objectif_depasse_sans_vente_immediate():
    """L'objectif (+2 %) active la sécurisation ; il ne déclenche aucune vente : le seuil reste sous le prix."""
    etat, seuils = suivre([100, 102.5])
    assert etat["active"] and seuils[-1] < 102.5 * (1 - R.marge_prix) + 1e-9


def test_vente_sur_franchissement_du_seuil_banc():
    df = minutes(BASE + list(np.linspace(100, 106, 60)) + list(np.linspace(106, 100, 60)) + [100] * 200)
    ops = SP.simuler(df, "TEST-EUR", [int(df.index[3000])], SP.Politique("p", R), SP.Couts(0.0025, 0.001, 0.0),
                     independantes=True)
    assert len(ops) == 1 and ops[0].motif == "seuil de sécurisation franchi"
    assert ops[0].rendement_net > 0.02                          # gain sécurisé (sommet +6 %)


def test_frais_et_glissement_couverts_des_l_activation():
    r = SG.Regles(methode="fixe", activation=0.01, ecart_fixe=0.05, ecart_max=0.06)
    etat, seuils = suivre([100, 101.2], r=r)
    # écart 5 % sous le sommet serait sous le prix d'achat : le seuil est relevé à l'équilibre net
    assert seuils[-1] == pytest.approx(SG.prix_equilibre(100.0, r), rel=1e-9)
    assert SG.gain_net(seuils[-1], 100.0, r) == pytest.approx(0.0, abs=1e-12)


def test_glissement_important_elargit_la_distance():
    d1 = SG.distance(SG.Regles(methode="paliers"), 0.03, None, 0.0005)
    d2 = SG.distance(SG.Regles(methode="paliers", glissement=0.02), 0.03, None, 0.0005)
    assert d2 > d1 and d2 >= 0.02


def test_distance_adaptee_a_la_volatilite_et_bornee():
    r = SG.Regles(methode="volatilite", k_vol=3.0)
    assert SG.distance(r, 0.05, 0.002, None) == pytest.approx(0.006)   # borne basse
    assert SG.distance(r, 0.05, 0.01, None) == pytest.approx(0.03)
    assert SG.distance(r, 0.05, 0.1, None) == pytest.approx(r.ecart_max)


@pytest.mark.parametrize("prix", [float("nan"), 0.0, -1.0, float("inf")])
def test_donnee_invalide_ne_change_rien(prix):
    etat, _ = suivre([100, 104])
    e2, s2, raisons = SG.mettre_a_jour(etat, entree=100, stop_initial=95, prix=prix, now_ms=9, r=R)
    assert e2 == etat and s2 == etat["seuil"] and "invalide" in raisons[0]


def test_redemarrage_avec_position_ouverte_reprend_l_etat_enregistre():
    import json
    etat, _ = suivre([100, 106])
    relu = json.loads(json.dumps(etat))                         # comme position_meta relue après redémarrage
    e2, s2, _ = SG.mettre_a_jour(relu, entree=100, stop_initial=95, prix=103, now_ms=99, r=R)
    assert s2 == etat["seuil"] and e2["pic"] == 106


def test_renfort_ne_rabaisse_pas_un_seuil_acquis_sous_le_prix():
    etat, _ = suivre([100, 106])
    e2, s2, raisons = SG.mettre_a_jour(etat, entree=102, stop_initial=95, prix=106, now_ms=5, r=R)
    assert s2 == etat["seuil"] and "réinitialisé" in raisons[0]


def test_resume_distingue_perte_et_securisation():
    etat, _ = suivre([100, 101])
    assert SG.resume(etat, 101, 100.25, R)["type_protection"] == "limitation des pertes"
    etat, _ = suivre([100, 106])
    res = SG.resume(etat, 104, 100.25, R)
    assert res["type_protection"] == "sécurisation des gains" and res["abandonne_depuis_sommet"] > 0
    assert "garanti" in res["note"]


# ------------------------------------------------------------------ banc causal
BASE = [100.0, 100.4] * 1500        # oscillation régulière : ATR 1 h non nul (stop initial ≈ 99 €)
def minutes(closes: list[float], t0: int = 1_700_000_040_000) -> pd.DataFrame:
    t0 = t0 // 60_000 * 60_000
    c = np.asarray(closes, float)
    o = np.r_[c[0], c[:-1]]
    return pd.DataFrame({"open": o, "high": np.maximum(o, c), "low": np.minimum(o, c), "close": c,
                         "volume": np.ones(len(c))}, index=t0 + np.arange(len(c)) * 60_000)


def test_hausse_puis_retournement_brutal_actuelle_rend_tout():
    path = BASE + list(np.linspace(100, 112, 120)) + list(np.linspace(112, 90, 30)) + [90] * 100
    df = minutes(path)
    t = int(df.index[3000])
    c = SP.Couts(0.0025, 0.001, 0.0)
    act = SP.simuler(df, "T", [t], SP.Politique("actuelle"), c, independantes=True)[0]
    sec = SP.simuler(df, "T", [t], SP.Politique("p", R), c, independantes=True)[0]
    assert act.rendement_net < 0 < sec.rendement_net
    assert act.abandonne > 0.10 and sec.abandonne < 0.05


def test_correction_temporaire_puis_reprise_volatilite_large_conserve():
    path = BASE + list(np.linspace(100, 105, 30)) + list(np.linspace(105, 103.5, 10)) + \
        list(np.linspace(103.5, 110, 30)) + [110] * 50 + list(np.linspace(110, 100, 10)) + [100] * 50
    df = minutes(path)
    t = int(df.index[3000])
    large = SP.Politique("l", SG.Regles(methode="fixe", activation=0.02, ecart_fixe=0.03))
    op = SP.simuler(df, "T", [t], large, SP.Couts(0.0025, 0.001, 0.0), independantes=True)[0]
    assert op.pic_vendable >= 109.9                             # la correction de 1,4 % n'a pas fait vendre


def test_causalite_aucune_connaissance_du_futur():
    """Modifier les prix APRÈS la sortie ne change ni la sortie ni les seuils (métamorphique)."""
    base = BASE + list(np.linspace(100, 108, 60)) + list(np.linspace(108, 101, 40))
    a = minutes(base + [101] * 300)
    b = minutes(base + list(np.linspace(101, 150, 300)))
    t = int(a.index[3000])
    pa = SP.simuler(a, "T", [t], SP.Politique("p", R), SP.COUTS_NORMAUX, independantes=True)[0]
    pb = SP.simuler(b, "T", [t], SP.Politique("p", R), SP.COUTS_NORMAUX, independantes=True)[0]
    assert (pa.t_sortie, pa.prix_sortie, pa.seuils) == (pb.t_sortie, pb.prix_sortie, pb.seuils)


def test_aucun_objectif_ni_stop_avant_l_execution_de_l_achat():
    """Le plus haut de la minute d'achat ne compte pas avant l'exécution ; le seuil n'existe qu'après une clôture."""
    df = minutes(BASE + [130] + [130] * 5)
    t = int(df.index[3000])
    op = SP.simuler(df, "T", [t], SP.Politique("o", objectif_fixe=0.02), SP.Couts(0.0, 0.0, 0.0), independantes=True)
    # achat à l'ouverture (dernière clôture : 100,4) ; la minute d'achat monte à 130 : l'objectif est atteint DANS la
    # minute, au prix d'entrée +2 % (jamais au plus haut de la minute, ni avant l'exécution)
    assert op and op[0].prix_entree == pytest.approx(100.4) and op[0].prix_sortie == pytest.approx(100.4 * 1.02)


def test_gap_sous_le_seuil_execute_a_l_ouverture_pas_au_seuil():
    path = BASE + list(np.linspace(100, 106, 60))
    df = minutes(path + [100, 100])
    df.iloc[-2, df.columns.get_loc("open")] = 99.0
    df.iloc[-2, df.columns.get_loc("low")] = 99.0
    op = SP.simuler(df, "T", [int(df.index[3000])], SP.Politique("p", R), SP.Couts(0.0, 0.0, 0.0),
                    independantes=True)[0]
    assert op.prix_sortie == pytest.approx(99.0)


def test_reentree_bornee_pas_de_boucle():
    df = minutes(BASE + [100, 101] * 2000)
    entrees = [int(t) for t in df.index[3000::5]]
    ops = SP.simuler(df, "T", entrees, SP.Politique("o", objectif_fixe=0.005), SP.Couts(0.0, 0.0, 0.0),
                     attente_reentree_min=30, reentrees_max_24h=3)
    assert len(ops) <= 3 * math.ceil(4000 / 1440)
    assert all(b.t_entree >= a.t_sortie + 30 * 60_000 for a, b in zip(ops, ops[1:]))


def test_entrees_acceleration_causales():
    rng = np.random.default_rng(0)
    c = 100 * np.exp(np.cumsum(rng.normal(0, 0.002, 6000)))
    a = minutes(list(c))
    b = minutes(list(c[:5000]) + list(c[5000:] * 1.5))
    ea, eb = SP.entrees_acceleration(a), SP.entrees_acceleration(b)
    lim = int(a.index[5000]) - 300_000
    assert [t for t in ea if t < lim] == [t for t in eb if t < lim]


def test_resample_ne_masque_aucun_trou():
    df = minutes([100.0] * 20).drop(index=[1_700_000_040_000 // 60_000 * 60_000 + 120_000])
    d5 = SP.resample(df, SP.M5)
    assert len(d5) < 4
