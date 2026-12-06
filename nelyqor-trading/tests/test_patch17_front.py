"""PATCH 17 — non-régression de la PWA : précision des prix très bas, STOP relié dès le démarrage, aucun rafraîchissement
en arrière-plan, identifiants de graphiques stables (pas de reconstruction ni de fuite), mise à jour en place.
Les mesures réelles (navigateur iPhone émulé) : scripts/endurance_pwa.cjs, scripts/audit_boutons_pwa.cjs."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP = (ROOT / "frontend/app.js").read_text()


@pytest.mark.skipif(not shutil.which("node"), reason="node absent")
def test_precision_des_prix_tres_bas():
    js = """import('{}').then((m) => console.log(JSON.stringify([0.0000006123, 0.00001234, 0.5, 3.21, 65000].map((v) =>
      [m.decimales(v), m.prixFmt(v)]))))""".format((ROOT / "frontend/position.js").as_uri())
    out = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True, timeout=30).stdout)
    # au moins 4 chiffres significatifs, jamais « 0,00 € » pour un prix positif
    assert out[0][1].replace(" ", "").startswith("0,0000006123")
    assert out[1][1].startswith("0,00001234")
    assert out[4][0] == 2
    # la liste des marchés utilise désormais la même règle (avant : 8 décimales au plus)
    assert "maximumFractionDigits: decimales(v)" in APP


def test_stop_relie_des_le_demarrage():
    start = APP[APP.index("function start() {"):]
    assert '$("#fab-stop").onclick = () => askStop(cmd);' in start[:400]
    assert "async function cmd(path, body)" in APP  # fonction de module, plus créée dans bind()


def test_rien_en_arriere_plan_et_relecture_au_retour():
    start = APP[APP.index("function start() {"):]
    assert start.count("visible()") >= 5
    assert 'document.addEventListener("visibilitychange"' in start
    assert 'if (document.visibilityState !== "hidden") pastilleDirect();' in APP


def test_identifiants_de_graphiques_stables_et_purges():
    assert "++geoSeq" not in APP and "empreinte(" in APP
    assert "purgerGeo()" in APP
    # écouteurs posés une seule fois par nœud conservé (mise à jour en place)
    assert APP.count("LIES.has(") >= 3


def test_fond_met_a_jour_en_place_sans_bandeau_de_cache():
    assert "render({ frais: true, fond: true })" in APP
    assert "remplacerModifie(v, html)" in APP
