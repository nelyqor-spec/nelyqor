"""PATCH 23 — sous-ensemble RAPIDE des scénarios obligatoires (le banc complet : scripts/scenarios_patch23.py) et
garde-fou « stop sous le prix vivant »."""
from __future__ import annotations

import asyncio
from decimal import Decimal
from types import SimpleNamespace

from backend.runner import stop_sous_le_marche
from tests import scenarios_moteur as SM


def test_stop_au_dessus_du_prix_vivant_refuse() -> None:
    p = SimpleNamespace(details={"stop": 101.5})
    assert stop_sous_le_marche(p, Decimal("96.3"), Decimal("96.2")) is not None       # série en retard après un krach
    assert stop_sous_le_marche(p, Decimal("104.6"), None) is None                     # stop sous le prix : accepté
    assert stop_sous_le_marche(p, None, Decimal("101.5")) is not None                 # repli sur le dernier prix
    assert stop_sous_le_marche(SimpleNamespace(details={}), Decimal("1"), None) is None
    assert stop_sous_le_marche(p, None, None) is None                                  # prix inconnu : autres gardes


def test_hausse_rapide_captee_par_le_nouveau_moteur_manquee_par_l_ancien(tmp_path) -> None:
    nom = "hausse_rapide_quelques_secondes"
    anc = asyncio.run(SM.executer(tmp_path, nom, "ancien"))
    nouv = asyncio.run(SM.executer(tmp_path, nom, "nouveau"))
    assert anc["opportunites_manquees"] == 1                       # décision à l'heure ronde seulement (cause d'origine)
    assert all((m - 3600) % 3600 == 0 for m in anc["minutes_achat"])
    assert nouv["opportunites_manquees"] == 0 and nouv["delai_detection_s"][0] <= 10
    for r in (anc, nouv):
        assert r["doublons"] == 0 and r["erreurs_boucle"] == 0
    assert nouv["latence_interne_ms"]["p95"] < 1000 and nouv["latence_interne_ms"]["p50"] < 250


def test_executions_de_la_meme_milliseconde_dans_l_ordre_d_enregistrement(tmp_path) -> None:
    """Un achat et une vente enregistrés à la MÊME milliseconde : l'ordre est celui de l'enregistrement (rowid), jamais
    celui de l'identifiant (aléatoire). Avant : positions fusionnées ou vente lue avant l'achat selon le tirage."""
    from backend.api.activite import cycles
    from backend.storage.db import Database
    db = Database(tmp_path / "f.db")
    lignes = [("mm", 1000, "buy", "1", "100"), ("zz", 2000, "sell", "1", "99"),     # vente enregistrée d'abord…
              ("aa", 2000, "buy", "1", "98"), ("bb", 3000, "sell", "1", "97")]      # …identifiant de l'achat plus petit
    for i, ts, side, a, px in lignes:
        db.exec("INSERT INTO fills (id, intent_id, ts, market, side, amount, price, fee, fee_currency, fee_eur, taker, mode) "
             "VALUES (?, NULL, ?, 'BTC-EUR', ?, ?, ?, '0', 'EUR', '0', 1, 'simulation')", (i, ts, side, a, px))
    cyc, _ = cycles(db, "simulation")
    assert [(c["ouverture_ms"], c["cloture_ms"], float(c["resultat_eur"])) for c in cyc] == [(1000, 2000, -1.0),
                                                                                             (2000, 3000, -1.0)]
