"""PATCH 18 — courbes de prix (style « marché ») : périodes, résolution adaptée, transactions réelles, temps réel,
largeur mobile. Affichage UNIQUEMENT : les bougies OHLC internes du moteur ne sont ni lues ni modifiées ici."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from backend.graphiques.courbe import PERIODES, construire, transactions_depuis
from backend.graphiques.direct import Abonnements, Direct
from backend.graphiques.magasin import Magasin
from tests.test_v2026_12_graphiques_direct import api  # noqa: F401  (fixture)

ROOT = Path(__file__).resolve().parents[1]
FRONT = ROOT / "frontend"
APP = (FRONT / "app.js").read_text()
CSS = (FRONT / "app.css").read_text()
M = 60_000
NOW = 1_780_000_000_000 // 86_400_000 * 86_400_000 + 13 * 3_600_000   # un jour à 13 h UTC


def _bougie(t: int, c: float) -> list[float]:
    return [t, c, c * 1.001, c * 0.999, c, 1.0]


def _magasin(racine: Path, marche: str = "BTC-EUR") -> None:
    mag = Magasin(racine)
    for u, pas, n in (("15m", 900_000, 800), ("1h", 3_600_000, 800), ("4h", 14_400_000, 600), ("1d", 86_400_000, 900)):
        t0 = (NOW // pas) * pas - n * pas
        mag.ajouter(marche, u, [_bougie(t0 + i * pas, 100 + i % 7) for i in range(n)], NOW)


def _direct(racine: Path, marche: str = "BTC-EUR", trades: list[tuple[int, float]] | None = None) -> Direct:
    d = Direct(racine, horloge=lambda: NOW)
    d.suivre_transactions(marche)
    bg = {"1m": [_bougie(NOW // M * M - i * M, 200 + i % 3) for i in range(1, 300)],
          "5m": [_bougie(NOW // 300_000 * 300_000 - i * 300_000, 300) for i in range(1, 290)]}
    tr = [{"id": f"t{i}", "timestamp": t, "price": str(p), "amount": "0.1", "side": "buy"}
          for i, (t, p) in enumerate(trades or [(NOW - 5 * M, 201.0), (NOW - 90_000, 202.5), (NOW - 20_000, 203.0)])]
    d.rattraper(marche, tr, bg)
    d.recevoir({"event": "ticker", "market": marche, "lastPrice": "203.5", "bestBid": "203.4", "bestAsk": "203.6"})
    d.ecrire()
    return d


# ---------------------------------------------------------------- périodes et résolution adaptée
def test_onze_periodes_et_resolution_adaptee():
    assert list(PERIODES) == ["1m", "5m", "15m", "1h", "4h", "24h", "7j", "30j", "90j", "1a", "tout"]
    assert {k: v[1] for k, v in PERIODES.items()} == {
        "1m": "transactions", "5m": "transactions", "15m": "transactions", "1h": "1m", "4h": "1m", "24h": "5m",
        "7j": "15m", "30j": "1h", "90j": "4h", "1a": "1d", "tout": "1d"}


def test_chaque_periode_donne_une_courbe_coherente(tmp_path):
    _magasin(tmp_path)
    _direct(tmp_path)
    for per, (duree, res) in PERIODES.items():
        r = construire(tmp_path, "BTC-EUR", per, NOW)
        assert r["disponible"], per
        ts = [p[0] for p in r["points"]]
        assert ts == sorted(ts), per                                     # temps croissant
        if duree:
            assert ts[0] >= NOW - duree and ts[-1] <= NOW, per           # dans la fenêtre demandée
        assert r["dernier"] == 203.5 and r["queue"] == [NOW, 203.5]     # dernier prix échangé (ticker)
        assert r["base"] == r["points"][0][1]
        assert abs(r["variation_eur"] - (r["dernier"] - r["base"])) < 1e-9
        assert r["resolution"] == res


def test_transactions_reelles_en_escalier_sans_point_invente(tmp_path):
    _magasin(tmp_path)
    _direct(tmp_path)
    r = construire(tmp_path, "BTC-EUR", "5m", NOW)
    assert r["trace"] == "escalier"
    # point de départ = prix de la dernière transaction AVANT la période, puis les transactions exactes, puis le ticker
    assert r["points"] == [[NOW - 5 * M, 201.0], [NOW - 90_000, 202.5], [NOW - 20_000, 203.0]]
    assert r["queue"] == [NOW, 203.5]
    r1 = construire(tmp_path, "BTC-EUR", "1m", NOW)
    assert r1["points"][0] == [NOW - M, 202.5] and r1["points"][1] == [NOW - 20_000, 203.0]


def test_avant_la_couverture_des_transactions_bougies_1min_reelles(tmp_path):
    _magasin(tmp_path)
    _direct(tmp_path, trades=[(NOW - 3 * M, 210.0), (NOW - M, 211.0)])
    r = construire(tmp_path, "BTC-EUR", "15m", NOW)
    couv = r["transactions"]["couverture_ms"]
    assert couv == NOW - 3 * M
    avant = [p for p in r["points"] if p[0] < couv]
    assert avant and all(p[0] % M == 0 for p in avant)            # clôtures de bougies 1 min (heure de clôture)
    assert [p for p in r["points"] if p[0] >= couv][:2] == [[NOW - 3 * M, 210.0], [NOW - M, 211.0]]


def test_donnees_en_retard_signalees(tmp_path):
    _magasin(tmp_path)
    _direct(tmp_path)
    assert not construire(tmp_path, "BTC-EUR", "24h", NOW)["en_retard"]
    r = construire(tmp_path, "BTC-EUR", "24h", NOW + 2 * 3_600_000)     # plus rien reçu depuis 2 h
    assert r["en_retard"] and r["retard_ms"] >= 2 * 3_600_000


def test_marche_jamais_telecharge_indisponible_sans_courbe_inventee(tmp_path):
    r = construire(tmp_path, "XYZ-EUR", "24h", NOW)
    assert not r["disponible"] and r["points"] == []


def test_parametres_invalides(tmp_path):
    with pytest.raises(ValueError):
        construire(tmp_path, "../x", "24h", NOW)
    with pytest.raises(ValueError):
        construire(tmp_path, "BTC-EUR", "2h", NOW)


# ---------------------------------------------------------------- service en direct : canal trades
def test_trades_websocket_dedoublonnes_bornes_et_ecrits(tmp_path):
    t = {"now": NOW}
    d = Direct(tmp_path, horloge=lambda: t["now"])
    d.suivre_transactions("ETH-EUR")
    ev = {"event": "trade", "market": "ETH-EUR", "id": "a", "timestamp": NOW - 1000, "price": "3000.5",
          "amount": "0.2", "side": "sell"}
    d.recevoir(ev)
    d.recevoir(ev)                                                 # doublon (WS + rattrapage) : ignoré
    d.recevoir({**ev, "id": "b", "price": "-1"})                   # incohérente : rejetée
    d.rattraper("ETH-EUR", [{**ev, "id": "z", "timestamp": NOW - 5000, "price": "2999"}, ev], {})
    d.ecrire()
    f = json.loads((tmp_path / "ETH-EUR" / "transactions.json").read_text())
    assert f["suivi"] and f["transactions"] == [[NOW - 5000, 2999.0, 0.2], [NOW - 1000, 3000.5, 0.2]]
    assert f["couverture_ms"] == NOW - 5000
    tx, couv = transactions_depuis(tmp_path, "ETH-EUR", NOW - 2000)
    assert tx == [[NOW - 1000, 3000.5]] and couv == NOW - 5000
    # fenêtre de 20 min : la dernière transaction AVANT la fenêtre est gardée (prix de départ), les autres non
    t["now"] = NOW + 30 * M
    d.recevoir({**ev, "id": "c", "timestamp": NOW + 30 * M - 10, "price": "3001"})
    assert [x[0] for x in d.transactions["ETH-EUR"]] == [NOW - 1000, NOW + 30 * M - 10]
    assert d.couverture["ETH-EUR"] == NOW - 1000
    # désabonnement : fichier marqué non suivi -> l'API ne s'y fie plus
    d.arreter_transactions("ETH-EUR")
    d.ecrire()
    assert transactions_depuis(tmp_path, "ETH-EUR", 0) == ([], None)


def test_trades_seulement_pour_les_marches_consultes():
    ab = Abonnements(["BTC-EUR", "ETH-EUR"])
    assert ab.transactions_a_changer(["SOL-EUR"]) == (["SOL-EUR"], [])
    assert ab.transactions_a_changer(["SOL-EUR", "ADA-EUR"]) == (["ADA-EUR"], [])
    assert ab.transactions_a_changer([]) == ([], ["ADA-EUR", "SOL-EUR"])
    assert len(ab.transactions_a_changer([f"C{i}-EUR" for i in range(50)])[0]) == 20     # borné


def test_bougies_recentes_cloturees_ajoutees_en_direct(tmp_path):
    d = _direct(tmp_path)
    t0 = NOW // M * M
    d.recevoir({"event": "candle", "market": "BTC-EUR", "interval": "1m", "candle": [[t0, "1", "1", "1", "1", "1"]]})
    d.recevoir({"event": "candle", "market": "BTC-EUR", "interval": "1m",
                "candle": [[t0 + M, "2", "2", "2", "2", "1"]]})            # la précédente est clôturée
    assert d.recentes["BTC-EUR"]["1m"][-1][0] == t0


# ---------------------------------------------------------------- API : route, mémoire courte, WebSocket
def test_api_courbe_et_flux_transactions(api):  # noqa: F811
    c, pw, tmp_path, _ = api
    g = tmp_path / "g"
    assert c.get("/api/courbe/BTC-EUR?periode=24h").status_code == 401
    c.post("/api/login", json={"password": pw})
    now = int(time.time() * 1000)
    d = Direct(g)
    d.suivre_transactions("BTC-EUR")
    d.rattraper("BTC-EUR", [{"id": "1", "timestamp": now - 30_000, "price": "50000", "amount": "0.01"}],
                {"5m": [_bougie(now // 300_000 * 300_000 - i * 300_000, 49_000) for i in range(1, 280)]})
    d.recevoir({"event": "ticker", "market": "BTC-EUR", "lastPrice": "50010"})
    d.ecrire()
    r = c.get("/api/courbe/BTC-EUR?periode=24h").json()
    assert r["disponible"] and r["resolution"] == "5m" and r["dernier"] == 50010
    assert (tmp_path / "dem" / "BTC-EUR").exists()                   # marché consulté : passe en direct
    assert c.get("/api/courbe/BTC-EUR?periode=3j").status_code == 400
    r5 = c.get("/api/courbe/BTC-EUR?periode=5m").json()
    assert [now - 30_000, 50000.0] in r5["points"]
    ck = {"cookie": f"nq_session={c.cookies['nq_session']}"}
    with c.websocket_connect(f"/api/direct/BTC-EUR?unite=1m&transactions=1&depuis={now - 30_000}", headers=ck) as ws:
        m = ws.receive_json()
        assert m["transactions"] == []                                 # déjà affichée : non renvoyée
        d.recevoir({"event": "trade", "market": "BTC-EUR", "id": "2", "timestamp": now + 1, "price": "50020",
                    "amount": "0.5"})
        d.ecrire()
        tx = g / "BTC-EUR" / "transactions.json"
        os.utime(tx, (time.time() + 2, time.time() + 2))
        for _ in range(40):
            m = ws.receive_json()
            if m.get("transactions"):
                break
        assert m["transactions"] == [[now + 1, 50020.0]]


# ---------------------------------------------------------------- affichage mobile
def test_canvas_dimensionne_par_css_jamais_par_ses_pixels():
    # cause du défaut iPhone : #g-chart sans taille CSS -> la largeur interne (×3) devenait sa largeur affichée et
    # grossissait à chaque dessin (900 -> 8 100 -> 72 900 px) : page dézoomée, boutons coupés, graphique vide
    assert "canvas,img,svg,video,table{max-width:100%;}" in CSS.replace(" ", "")
    c = (FRONT / "courbe.js").read_text()
    assert "getBoundingClientRect" in c and "ResizeObserver" in c
    assert "overflow-x:hidden" in CSS.replace(" ", "")


def test_page_graphique_courbe_et_onze_periodes():
    g = APP[APP.index("async graphique()"):APP.index("async actus()")]
    assert "chandeliers(" not in g and 'htmlCourbe("g", d, u)' in g
    assert "data-gper" in APP and "PERIODES_COURBE.map" in APP
    assert "Dernière donnée" in APP and 'transactions=1' in (FRONT / "direct.js").read_text()


@pytest.mark.skipif(shutil.which("node") is None, reason="node absent")
def test_fusion_en_direct_cote_application():
    code = """
import { fusionTransactions, fusionBougies, fenetre } from './courbe.js';
const pts = [[1000, 10], [2000, 11]];
const a = fusionTransactions(pts, [[1500, 99], [2000, 11], [2500, 12], [3000, 13]]);
const b = fusionBougies([[60000, 1], [120000, 2]], [[60000, 5, 5, 5, 3, 1], [120000, 1, 1, 1, 4, 1]], 60000, 150000);
const f = fenetre([[0, 1], [50, 2], [100, 3], [150, 4]], 120, 160);
console.log(JSON.stringify({ a, b, f }));
"""
    out = subprocess.run(["node", "--input-type=module", "-e", code], cwd=FRONT, capture_output=True, text=True,
                         check=True).stdout
    r = json.loads(out)
    assert r["a"] == [[1000, 10], [2000, 11], [2500, 12], [3000, 13]]   # jamais de recul dans le temps
    assert r["b"] == [[60000, 1], [120000, 3]]                          # bougie clôturée à 120000 : clôture 3
    assert r["f"] == [[120, 3], [150, 4]]                               # prix au début de la fenêtre conservé
