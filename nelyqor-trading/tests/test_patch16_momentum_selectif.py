"""PATCH 16 — momentum relatif sélectif multi-horizons (MS) : version vectorisée = version instant par instant,
causalité (ajout du futur sans effet), égalité en tête -> abstention, hystérésis, hasard apparié reproductible,
même logique branchée dans le moteur d'essai."""
from __future__ import annotations

import numpy as np
import pandas as pd

from backend.essai.momentum_selectif import (
    MethodeMS,
    ParamsMS,
    PolitiqueMS,
    choix_entree,
    hasard_apparie,
    maintenir,
    scores,
    scores_tous,
    simuler,
)
from backend.essai.moteur import instantanes_historiques
from tests.test_patch16_moteur_essai import Horloge, MoteurEssai, marches, rejouer

P = ParamsMS(fenetre_vol=96, horizons=(4, 16, 48), detention_max=48, seuil_entree=0.5, accord_entree=2)


def prix(n=1500, k=6, graine=5) -> pd.DataFrame:
    rng = np.random.default_rng(graine)
    f = rng.normal(0, 0.004, n)
    cols = {}
    for j in range(k):
        derive = 0.0004 if j == 2 else 0.0
        cols[f"C{j:02d}-EUR"] = 10 * np.exp(np.cumsum(f + derive + rng.normal(0, 0.006, n)))
    return pd.DataFrame(cols, index=np.arange(n, dtype="int64") * 900_000 + 1_760_000_400_000 // 900_000 * 900_000)


def test_vectorise_identique_instant_par_instant():
    c = prix(600)
    c.iloc[300, 1] = np.nan                                   # un trou
    logp = np.log(c.to_numpy(float))
    S, A, R, G = scores_tous(logp, P)
    for i in (0, P.calib - 2, P.calib - 1, 250, 300, 301, 450, 599):
        s, a, r, g = scores(logp, i, P)
        np.testing.assert_allclose(S[i], s, equal_nan=True, rtol=1e-9, atol=1e-12)
        np.testing.assert_allclose(A[i], a, equal_nan=True)
        np.testing.assert_allclose(R[i], r, equal_nan=True)


def test_invariance_au_futur():
    c = prix()
    tx_court = simuler(c.iloc[:1000], P)
    tx_long = simuler(c, P)
    fermees = [t for t in tx_court if t.motif != "fin"]
    assert fermees and [(t.actif, t.entree, t.sortie, t.brut_log) for t in fermees] == \
        [(t.actif, t.entree, t.sortie, t.brut_log) for t in tx_long[:len(fermees)]]


def test_delai_une_barre_et_carence():
    tx = simuler(prix(), P)
    assert tx
    for t in tx:
        assert t.entree == t.decision_entree + 1 and t.sortie >= t.decision_sortie + 1
    for a, b in zip(tx, tx[1:], strict=False):
        assert b.decision_entree >= a.sortie + P.carence


def test_egalite_en_tete_abstention_et_hysteresis():
    S = np.array([2.0, 2.0, 0.1])
    A = np.array([3.0, 3.0, 1.0])
    assert choix_entree(S, A, np.array([0.1, 0.1, 0.1]), P) is None
    assert choix_entree(np.array([2.0, 1.0, 0.1]), A, np.array([0.1, 0.1, 0.1]), P) == 0
    assert choix_entree(np.array([2.0, 1.0, 0.1]), A, np.array([-0.1, 0.1, 0.1]), P) is None  # 24 h propre < 0
    # maintien : seuil plus bas que l'entrée (on garde tant que le potentiel reste)
    assert maintenir(np.array([0.2, 0, 0]), np.array([2.0, 0, 0]), 0, P)
    assert not maintenir(np.array([-0.2, 0, 0]), np.array([2.0, 0, 0]), 0, P)


def test_hasard_apparie_reproductible():
    c = prix()
    tx = simuler(c, P)
    a, b = hasard_apparie(c, tx, tirages=50), hasard_apparie(c, tx, tirages=50)
    np.testing.assert_array_equal(a, b)


async def test_meme_logique_dans_le_moteur_d_essai(tmp_path):
    c = prix(400, k=4)
    d = {m: pd.DataFrame({"open": c[m], "high": c[m], "low": c[m], "close": c[m], "volume": 1.0},
                         index=pd.Index(c.index, name="ts")) for m in c.columns}
    meth = MethodeMS(P)
    h = Horloge()
    mo = MoteurEssai(tmp_path, [meth], marches(4), h, sortie=PolitiqueMS(meth))
    await rejouer(mo, h, list(instantanes_historiques(d)))
    for b in mo.bras.values():
        assert b.bilan.erreurs == 0, b.db.kv_get("derniere_erreur")
        assert b.bilan.achats >= 1
    mo.fermer()
