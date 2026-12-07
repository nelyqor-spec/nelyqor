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
