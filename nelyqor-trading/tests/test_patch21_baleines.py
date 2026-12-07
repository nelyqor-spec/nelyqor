"""PATCH 21 — surveillance des baleines : regroupement des transactions en ordres, seuil causal, murs du carnet, pression,
journal persistant, filtre expérimental (refus seulement, simulation seulement), API, onglet, étude reproductible."""
from __future__ import annotations

import json
from decimal import Decimal as D
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np

from backend.baleines import surveillance as B
from backend.core.clock import FakeClock
from tests.test_patch18_achats import _proposition_achat
from tests.test_resilience import make_engine

T0 = 1_770_000_000_000
ROOT = Path(__file__).resolve().parents[1]


def _calibrer(s: B.SurveillanceBaleines, mk: str, n: int = 400, eur: float = 100.0, t: int = T0) -> int:
    """n petits ordres (côtés alternés, 10 ms d'écart) puis recalcul du seuil."""
    for i in range(n):
        s.transaction(mk, t + 10 * i, 100.0, eur / 100.0, "buy" if i % 2 else "sell")
    t += 10 * n + 2000
    s.seconde(t)
    return t


def test_transactions_regroupees_en_ordres_meme_horodatage_et_meme_cote():
    s = B.SurveillanceBaleines()
    s.transaction("BTC-EUR", T0, 100.0, 1.0, "buy")
    s.transaction("BTC-EUR", T0 + 1, 100.1, 2.0, "buy")       # même ordre (≤ 2 ms, même côté)
    s.transaction("BTC-EUR", T0 + 1, 100.0, 1.0, "sell")      # autre côté : nouvel ordre
    s.transaction("BTC-EUR", T0 + 50, 100.0, 1.0, "sell")     # 49 ms plus tard : nouvel ordre
    s.seconde(T0 + 5000)
    assert s.ordres == 3 and s.recus == 4
    # version vectorisée de l'étude : même regroupement
    od = B.regrouper_ordres(np.array([T0, T0 + 1, T0 + 1, T0 + 50]), np.array([100.0, 100.1, 100.0, 100.0]),
                            np.array([1.0, 2.0, 1.0, 1.0]), np.array([True, True, False, False]))
    assert len(od["eur"]) == 3 and od["n"].tolist() == [2, 1, 1] and abs(od["eur"][0] - 300.2) < 1e-9


def test_seuil_causal_plancher_avant_calibrage_puis_centile():
    assert B.seuil_baleine(np.full(10, 1e6)) == (B.PLANCHER_NON_CALIBRE_EUR, False)
    seuil, ok = B.seuil_baleine(np.full(1000, 100.0))
    assert ok and seuil == B.PLANCHER_EUR                    # jamais sous le plancher absolu
    x = np.linspace(1, 100_000, 1000)
    assert B.seuil_baleine(x)[0] == np.quantile(x, B.QUANTILE)
    # seuil de l'étude historique : chaque ordre est jugé sur les ordres ANTÉRIEURS seulement
    ts = np.arange(2000) * 61_000
    eur = np.r_[np.full(1999, 100.0), 1e9]
    s = B.seuils_causaux(ts, eur)
    assert s[-1] == B.PLANCHER_EUR and s[0] == B.PLANCHER_NON_CALIBRE_EUR


def test_gros_ordre_detecte_journalise_et_pression():
    s = B.SurveillanceBaleines()
    t = _calibrer(s, "ETH-EUR")
    assert s.marches["ETH-EUR"].calibre and s.marches["ETH-EUR"].seuil == B.PLANCHER_EUR
    assert s.pression("ETH-EUR", t)["etat"] == "insuffisant"
    for i in range(3):
        s.transaction("ETH-EUR", t + i * 10_000, 2000.0, 10.0, "buy")       # 20 000 € chacun
    s.seconde(t + 40_000)
    ev = [e for e in s.evenements if e["type"] == "ordre_baleine"]
    assert len(ev) == 3 and ev[0]["cote"] == "achat" and ev[0]["eur"] == 20_000 and ev[0]["seuil_calibre"]
    p = s.pression("ETH-EUR", t + 40_000)
    assert p["etat"] == "accumulation" and p["solde_eur"] == 60_000 and 0 < p["part_volume"] <= 1
    for i in range(20):                                                     # 400 000 € vendus contre 60 000 € achetés
        s.transaction("ETH-EUR", t + 50_000 + i * 5_000, 2000.0, 10.0, "sell")
    s.seconde(t + 200_000)
    assert s.pression("ETH-EUR", t + 200_000)["etat"] == "distribution"
    assert s.pression("ETH-EUR", t + 200_000 + 2 * 3_600_000)["etat"] == "insuffisant"   # fenêtre glissante d'1 h
    assert s.pression("XRP-EUR", t)["etat"] == "insuffisant"                          # aucune donnée : jamais inventée


def test_donnees_invalides_ignorees_et_mode_arret():
    s = B.SurveillanceBaleines()
    for px, q, c in ((0, 1, "buy"), (1, -1, "buy"), (float("nan"), 1, "buy"), (1, 1, "inconnu")):
        s.transaction("BTC-EUR", T0, px, q, c)
    assert s.recus == 0
    s.mode = "arret"
    s.transaction("BTC-EUR", T0, 100, 1, "buy")
    s.carnet("BTC-EUR", [(100.0, 1.0)], [(101.0, 1.0)], T0)
    assert s.recus == 0 and not s.marches


def _carnet(mur_q: float) -> tuple[list[tuple[float, float]], list[tuple[float, float]]]:
    bids = [(100.0 - 0.1 * i, 10.0) for i in range(10)]
    bids[5] = (bids[5][0], mur_q)
    asks = [(100.1 + 0.1 * i, 10.0) for i in range(10)]
    return bids, asks


def test_murs_du_carnet_apparition_retrait_et_consommation():
    s = B.SurveillanceBaleines()
    s.carnet("SOL-EUR", *_carnet(2000.0), T0)                  # niveau à ≈ 199 000 € : mur acheteur
    m = s.marches["SOL-EUR"].murs
    assert len(m) == 1 and next(iter(m.values()))["cote"] == "achat"
    assert any(e["type"] == "mur_apparu" for e in s.evenements)
    s.carnet("SOL-EUR", *_carnet(10.0), T0 + 30_000)           # disparu sans être atteint
    assert not s.marches["SOL-EUR"].murs
    assert s.evenements[-1]["type"] == "mur_retire" and s.evenements[-1]["duree_s"] == 30
    s.carnet("SOL-EUR", *_carnet(10.0), T0 + 31_000)
    assert not s.marches["SOL-EUR"].murs                       # un niveau ordinaire n'est pas un mur


def test_avis_achat_observation_filtre_simulation_jamais_reel():
    s = B.SurveillanceBaleines()
    t = _calibrer(s, "BCH-EUR")
    for i in range(4):
        s.transaction("BCH-EUR", t + i * 5000, 500.0, 40.0, "sell")
    s.seconde(t + 30_000)
    now = t + 30_000
    a = s.avis_achat("BCH-EUR", now, "simulation")
    assert a["etat_1h"] == "distribution" and a["aurait_refuse"] and not a["refuse"]   # observation : aucun effet
    assert s.decisions[-1]["refuse"] is False
    s.mode = "filtre_simulation"
    assert s.avis_achat("BCH-EUR", now, "simulation")["refuse"] is True
    assert s.avis_achat("BCH-EUR", now, "real")["refuse"] is False                   # le réel n'est jamais filtré
    assert s.avis_achat("ETH-EUR", now, "simulation")["refuse"] is False             # sans données : jamais de refus
    for i in range(6):                                                               # accumulation : jamais un « bonus »
        s.transaction("ADA-EUR", now + i, 1.0, 50_000.0, "buy" if i % 2 == 0 else "sell")
    assert set(s.avis_achat("ADA-EUR", now, "simulation")) == {"mode_filtre", "etat_1h", "solde_1h_eur", "ordres_1h",
                                                              "aurait_refuse", "refuse"}


def test_publication_et_reprise_sans_perte():
    s = B.SurveillanceBaleines()
    t = _calibrer(s, "LINK-EUR")
    for i in range(3):
        s.transaction("LINK-EUR", t + i * 1000, 20.0, 1000.0, "buy")
    s.seconde(t + 10_000)
    s.avis_achat("LINK-EUR", t + 10_000, "simulation")
    pub = json.loads(json.dumps(s.publication(t + 10_000)))
    assert pub["marches"][0]["marche"] == "LINK-EUR" and pub["marches"][0]["fenetres"]["1h"]["etat"] == "accumulation"
    assert pub["limites"] and pub["parametres"]["quantile"] == B.QUANTILE
    s2 = B.SurveillanceBaleines()
    s2.restaurer(pub)
    assert [e["ts"] for e in s2.evenements] == [e["ts"] for e in s.evenements]
    assert s2.pression("LINK-EUR", t + 10_000)["etat"] == "accumulation"             # fenêtres reconstruites


async def test_moteur_flux_ws_publication_mode_et_redemarrage(tmp_path):
    from backend.market_data.models import OrderBook
    clock = FakeClock(T0)
    eng, db = make_engine(tmp_path, clock)
    assert eng.baleines.mode == "observation"                                      # défaut
    for m in ("reel", "real", "simulation", ""):
        assert not eng.set_baleines_mode(m)["ok"]
    book = OrderBook("BTC-EUR")
    book.bids = {D(str(100 - 0.1 * i)): D(10) for i in range(10)}
    book.bids[D("99.5")] = D(3000)
    book.asks = {D(str(100.1 + 0.1 * i)): D(10) for i in range(10)}
    mf = SimpleNamespace(book=book, resync_pending=False, last_received_ms=T0, last_exchange_ms=T0 - 40)
    eng.ws_feed = SimpleNamespace(markets={"BTC-EUR": mf}, stats=SimpleNamespace(latencies_ms=[40]))
    eng.hf_transaction("BTC-EUR", T0, 100.05, 0.2, "buy")
    await eng.hf_seconde()
    assert eng.baleines.recus == 1 and eng.baleines.marches["BTC-EUR"].murs
    eng.publier_haute_frequence()
    pub = db.kv_get("baleines")
    assert pub["transactions_recues"] == 1 and pub["marches"][0]["murs"][0]["cote"] == "achat"
    assert eng.set_baleines_mode("filtre_simulation")["ok"]
    assert db.one("SELECT COUNT(*) n FROM audit WHERE action='mode surveillance des baleines'")["n"] == 1
    eng2, _ = make_engine(tmp_path, clock)                                          # redémarrage : mode et journal repris
    assert eng2.baleines.mode == "filtre_simulation"
    assert [e["type"] for e in eng2.baleines.evenements] == [e["type"] for e in eng.baleines.evenements]


async def _engine_distribution(tmp_path: Any, mode: str) -> tuple[Any, Any, FakeClock]:
    clock = FakeClock(T0)
    eng, db = make_engine(tmp_path, clock)
    await eng.step()
    eng.set_baleines_mode(mode)
    t = _calibrer(eng.baleines, "ETH-EUR", t=clock.now_ms() - 600_000)
    for i in range(4):
        eng.baleines.transaction("ETH-EUR", t + i * 1000, 2000.0, 20.0, "sell")
    eng.baleines.seconde(clock.now_ms())
    assert eng.baleines.pression("ETH-EUR", clock.now_ms())["etat"] == "distribution"
    eng.decider.evaluate_entry = _proposition_achat({"ETH-EUR"}, [])  # type: ignore[method-assign]
    clock.advance(61_000)
    await eng.step()
    return eng, db, clock


async def test_observation_n_empeche_aucun_achat_mais_trace_le_contexte(tmp_path):
    eng, db, _ = await _engine_distribution(tmp_path, "observation")
    assert db.one("SELECT COUNT(*) n FROM fills WHERE mode='simulation' AND side='buy' AND market='ETH-EUR'")["n"] == 1
    assert eng.baleines.decisions and eng.baleines.decisions[-1]["refuse"] is False


async def test_filtre_simulation_refuse_l_achat_en_distribution(tmp_path):
    eng, db, _ = await _engine_distribution(tmp_path, "filtre_simulation")
    assert db.one("SELECT COUNT(*) n FROM fills WHERE side='buy' AND market='ETH-EUR'")["n"] == 0
    dec = db.one("SELECT accepted, reasons FROM decisions WHERE market='ETH-EUR' AND action='acheter' "
                 "ORDER BY rowid DESC LIMIT 1")
    assert dec["accepted"] == 0 and "filtre expérimental des baleines" in dec["reasons"]
    assert eng.baleines.decisions[-1]["refuse"] is True


def test_api_baleines_et_mode(tmp_path):
    from fastapi.testclient import TestClient

    from backend.api.app import create_app
    from backend.api.auth import AuthManager, hash_password
    from backend.core.config import Settings
    from backend.storage.channels import DisplayPublisher, open_command_writer
    from backend.storage.db import Database
    s = Settings(db_path=tmp_path / "e.db", role="api", secrets_dir=tmp_path, cookie_secure=True)
    db = Database(s.db_path)
    db.kv_set("baleines", {"ts": 5, "marches": [], "evenements": [{"ts": 1, "type": "ordre_baleine"}]}, 5)
    DisplayPublisher(db, s.display_file, lambda: 1).publish(force=True)
    open_command_writer(s.commands_file).close()
    pw = "un-mot-de-passe-solide-42"
    c = TestClient(create_app(s, AuthManager(hash_password(pw))), base_url="https://t")
    assert c.get("/api/baleines").status_code == 401
    h = {"X-CSRF-Token": c.post("/api/login", json={"password": pw}).json()["csrf"]}
    r = c.get("/api/baleines").json()
    assert r["publie"] and r["mode"] == "observation" and r["evenements"][0]["type"] == "ordre_baleine"
    for m in ("reel", "real", "simulation"):
        assert c.post("/api/control/baleines_mode", json={"mode": m}, headers=h).status_code == 422
    assert c.post("/api/control/baleines_mode", json={"mode": "filtre_simulation"}, headers=h).json()["status"] == "pending"
    assert c.post("/api/control/baleines_mode", json={"mode": "arret"}).status_code == 403   # CSRF exigé


def test_onglet_baleines_dans_l_application():
    html = (ROOT / "frontend" / "index.html").read_text()
    js = (ROOT / "frontend" / "app.js").read_text()
    assert 'data-tab="baleines"' in html and "async baleines()" in js
    assert '"/api/control/baleines_mode"' in js and 'data-baleines-mode' in js
    assert "Le mode réel n'est jamais concerné" in js


def test_etude_synthetique_bout_en_bout(tmp_path):
    import subprocess
    import sys
    out = tmp_path / "b.json"
    p = subprocess.run([sys.executable, str(ROOT / "scripts" / "etude_baleines.py"), "--synthetique", "--markets",
                        "BTC-EUR,ETH-EUR", "--out", str(out)], capture_output=True, text=True, timeout=300, cwd=tmp_path)
    assert p.returncode == 0, p.stderr[-2000:]
    r = json.loads(out.read_text())
    assert "SYNTHÉTIQUE" in r["source"]
    assert set(r["predictif_tous_marches"]["1h"]) >= {"reference_toutes_heures", "accumulation", "distribution"}
    assert r["couverture"]["BTC-EUR"]["baleines"] > 0


def test_optimisation_walk_forward_synthetique(tmp_path):
    """L'optimisation ne choisit une configuration qu'avec des trades TERMINÉS avant la fenêtre ; sinon elle reste en
    euros ; elle ne touche ni au module pré-enregistré ni au moteur."""
    import subprocess
    import sys

    sys.path.insert(0, str(ROOT / "scripts"))
    import optimisation_patch21 as O

    from backend.strategies import pro
    tr = {"a": [(0, 10, 0.05, "X")] * 150 + [(i * 86_400_000, i * 86_400_000 + 5, 0.01, "X") for i in range(-40, 0)],
          "b": [(0, 10, -0.01, "X")] * 200}
    wf = O.walk_forward(tr, [(20 * 86_400_000, 30 * 86_400_000), (30 * 86_400_000, 60 * 86_400_000)])
    assert wf["choix"][0]["configuration"] == "a"
    assert all(t[0] >= 20 * 86_400_000 for t in [x for x in tr["a"] if 20 * 86_400_000 <= x[0] < 60 * 86_400_000])
    assert O.walk_forward({"b": tr["b"]}, [(1000, 2000)])["choix"][0]["configuration"].startswith("EUROS")
    h = O.quatre_heures(__import__("pandas").DataFrame(
        {"open": [1.0] * 7, "high": [2.0] * 7, "low": [0.5] * 7, "close": [1.5] * 7, "volume": [1.0] * 7},
        index=[i * 3_600_000 for i in (0, 1, 2, 3, 4, 5, 6)]))
    assert list(h.index) == [0]                                  # la bougie 4 h incomplète (3 heures) est omise
    assert pro.ACTIVES_PAR_DEFAUT is False
    out = tmp_path / "o.json"
    p = subprocess.run([sys.executable, str(ROOT / "scripts" / "optimisation_patch21.py"), "--synthetique", "--markets",
                        "BTC-EUR,ETH-EUR", "--strategies", "liquidity_sweep,momentum_squeeze", "--out", str(out)],
                       capture_output=True, text=True, timeout=600, cwd=tmp_path)
    assert p.returncode == 0, p.stderr[-2000:]
    r = json.loads(out.read_text())
    assert "SYNTHÉTIQUE" in r["source"] and len(r["strategies"]["liquidity_sweep"]["walk_forward"]["choix"]) == 4
