"""PATCH 14 (accueil) — vue globale des trois portefeuilles FICTIFS indépendants : valeurs réelles uniquement,
date de démarrage, aucun historique inventé, aucune comptabilité fusionnée, persistance, une seule requête."""
from __future__ import annotations

import json
import shutil
import subprocess
import time
from decimal import Decimal
from pathlib import Path

import pytest

from backend.core.config import Settings
from backend.storage.channels import DisplayPublisher
from backend.storage.db import Database
from backend.strategies import persistance
from backend.strategies.adaptatif_direct import ObservateurAdaptatif
from backend.strategies.adaptative import FRAIS_TAKER

ROOT = Path(__file__).resolve().parents[1]
FE = ROOT / "frontend"
NODE = shutil.which("node")
PW = "un-mot-de-passe-solide-42"
MIN, H = 60_000, 3_600_000


def _photo(bid, ts):
    return {"bid": bid, "ask": bid * 1.001, "ts": ts}


def test_valeurs_relevees_chaque_minute_sans_valeur_inventee():
    ad = ObservateurAdaptatif(lambda o: None)
    t0 = 1_000 * H
    pf = ad.portefeuilles["500"]
    assert pf.acheter("ETH-EUR", 2000.0, 100.0, FRAIS_TAKER, t0 - 5 * MIN, {"configuration": "c", "regime": "lateral"})
    especes_avant = pf.especes
    for k in range(3):                                         # 3 minutes avec cours frais
        ad._valoriser(t0 + k * MIN, {"ETH-EUR": _photo(2100.0, t0 + k * MIN)})
    c = ad.courbes["500"]
    assert len(c["min"]) == 3 and len(c["h"]) == 1 and len(c["j"]) == 1   # dernier point réel de l'heure / du jour
    attendu = round(pf.especes + pf.positions["ETH-EUR"]["qte"] * 2100.0, 4)
    assert c["min"][-1][1] == attendu == c["h"][-1][1]
    assert ad.courbes["100"]["min"][-1][1] == 100.0          # portefeuille sans position : ses espèces
    # cours périmé (> 10 s) ou absent : AUCUN point pour ce portefeuille (pas de valeur reconstituée)
    ad._valoriser(t0 + 3 * MIN, {"ETH-EUR": _photo(2200.0, t0)})
    ad._valoriser(t0 + 4 * MIN, {})
    assert len(ad.courbes["500"]["min"]) == 3 and len(ad.courbes["100"]["min"]) == 5
    # date de démarrage : première opération enregistrée (antérieure au suivi), jamais un historique reconstitué
    assert ad.debut_ms["500"] == t0 - 5 * MIN and ad.debut_note["500"] == "première opération enregistrée"
    assert ad.debut_ms["100"] == t0 and ad.debut_note["100"] == "démarrage enregistré"
    assert min(x[0] for x in ad.courbes["500"]["min"]) == t0  # aucun point avant le premier relevé
    assert pf.especes == especes_avant                        # affichage seulement : rien n'est modifié
    e = ad.etat()["portefeuilles"]["500"]
    assert e["valeur_eur"] == attendu and e["investi_eur"] == 100.0 and e["positions"]["ETH-EUR"]["prix"] == 2100.0
    # changement d'heure : nouveau point horaire ; la fenêtre « minute » est bornée à 25 h
    ad._valoriser(t0 + 30 * H, {"ETH-EUR": _photo(2100.0, t0 + 30 * H)})
    assert len(ad.courbes["500"]["h"]) == 2 and len(ad.courbes["500"]["min"]) == 1


def test_historique_et_demarrage_conserves_apres_redemarrage(tmp_path):
    chemin = tmp_path / "engine.db"
    db = Database(chemin)
    ad = ObservateurAdaptatif(lambda o: None)
    persistance.restaurer(db, ad, None, None)
    ad.portefeuilles["100"].acheter("SOL-EUR", 150.0, 20.0, FRAIS_TAKER, 5 * H, {"configuration": "c", "regime": "r"})
    for k in range(4):
        ad._valoriser(6 * H + k * MIN, {"SOL-EUR": _photo(151.0, 6 * H + k * MIN)})
    persistance.sauver(db, 6 * H, ad, None, None)
    v = persistance.publier_courbes(db, 6 * H, ad, -1)
    assert v == ad.version_courbes and persistance.publier_courbes(db, 6 * H, ad, v) == v   # pas de réécriture inutile
    courbes, debut, especes = json.loads(json.dumps(ad.courbes)), dict(ad.debut_ms), ad.portefeuilles["100"].especes
    db.close()
    db2 = Database(chemin)
    ad2 = ObservateurAdaptatif(lambda o: None)
    persistance.restaurer(db2, ad2, None, None)
    assert ad2.courbes == courbes and ad2.debut_ms == debut                 # rien d'effacé, rien de recréé
    assert ad2.portefeuilles["100"].especes == especes                       # aucun portefeuille réinitialisé
    ad2._valoriser(6 * H + 10 * MIN, {"SOL-EUR": _photo(152.0, 6 * H + 10 * MIN)})
    assert ad2.debut_ms == debut and len(ad2.courbes["100"]["min"]) == 5     # la date de démarrage ne bouge pas


def _client(tmp_path):
    TestClient = pytest.importorskip("fastapi.testclient").TestClient
    from backend.api.app import create_app
    from backend.api.auth import AuthManager, hash_password

    s = Settings(db_path=tmp_path / "engine.db", role="api", secrets_dir=tmp_path, cookie_secure=True,
                 initial_capital_eur=Decimal("500"))
    now = int(time.time() * 1000)
    eng = Database(s.db_path)
    eng.kv_set("engine_heartbeat", {"mode": "simulation", "ts": now}, now)
    rows = [(now - k * MIN, "simulation", f"{500 + (k % 5):.2f}", "400", "100") for k in range(3 * 60)]
    with eng.tx() as cx:
        cx.executemany("INSERT INTO equity_snapshots VALUES(?,?,?,?,?)", rows)
    # portefeuilles virtuels : relevés réels sur les 60 dernières minutes seulement (démarrage récent)
    ad = ObservateurAdaptatif(lambda o: None)
    for k in range(60, -1, -1):
        t = now - k * MIN
        ad._valoriser(t, {})
        for nom in ("500", "100"):
            ad.courbes[nom]["min"][-1][1] = float(nom) + (k % 3)   # valeurs connues pour vérifier les sommes
    eng.kv_set("adaptatif_courbes", ad.courbes_etat(), now)
    eng.kv_set("haute_frequence", {"ts": now, "adaptatif": ad.etat()}, now)
    DisplayPublisher(eng, s.display_file, lambda: now).publish(force=True)
    return TestClient(create_app(s, AuthManager(hash_password(PW))), base_url="https://t"), now


def test_api_portefeuilles_une_requete_cumul_reel_et_comptabilites_separees(tmp_path):
    c, now = _client(tmp_path)
    assert c.get("/api/portefeuilles").status_code == 401
    c.post("/api/login", json={"password": PW})
    assert c.get("/api/portefeuilles?periode=2ans").status_code == 400
    for per in ("1h", "24h", "7j", "1m", "max"):
        assert c.get(f"/api/portefeuilles?periode={per}").status_code == 200
    d = c.get("/api/portefeuilles?periode=24h").json()
    p, a5, a1 = d["portefeuilles"]
    assert [x["cle"] for x in d["portefeuilles"]] == ["principal", "500", "100"]
    assert d["total"]["capital_initial_eur"] == "1100.0" or Decimal(d["total"]["capital_initial_eur"]) == 1100
    assert d["mode"] == "simulation" and "portfolio" not in d                 # pas de doublon de /api/portfolio
    assert p["disponible_eur"] == "400" and p["investi_eur"] == "100"
    assert Decimal(d["total"]["valeur_eur"]) == Decimal(p["valeur_eur"]) + Decimal(a5["valeur_eur"]) + Decimal(a1["valeur_eur"])
    # cumul : seulement là où les trois valeurs réelles existent (pas avant le démarrage des virtuels)
    cum = d["total"]["points"]
    debut_virtuels = min(x[0] for x in a5["points"])
    assert cum and cum[0][0] >= debut_virtuels and d["total"]["depuis_ms"] == cum[0][0]
    vp = {t: Decimal(str(v)) for t, v in p["points"]}
    def der(pts, t):
        return Decimal(str([x for x in pts if x[0] <= t][-1][1]))

    for t, v in cum:
        assert Decimal(v) == (vp[t] + der(a5["points"], t) + der(a1["points"], t)).quantize(Decimal("0.01"))
    reels = {float(x) + k for x in ("500", "100") for k in range(3)}
    assert {x[1] for x in a5["points"] + a1["points"]} <= reels               # aucune valeur inventée
    assert a5["debut_ms"] and a5["debut_note"] and "fictifs" in d["note"].lower()


@pytest.mark.skipif(NODE is None, reason="node absent")
def test_courbe_monotone_passe_par_les_points_sans_depasser():
    code = """import { pfGeom, cheminMonotone } from "./ui.js";
const pts = [[0,100],[1,103],[2,103],[3,99],[4,99.5],[5,108]];
const g = pfGeom(pts, 300, 120), d = cheminMonotone(g.pts);
const nums = d.replace(/[MC]/g, " ").trim().split(/[ ,]+/).map(Number);
const ys = nums.filter((_, i) => i % 2 === 1);
console.log(JSON.stringify({ n: g.pts.length, min: Math.min(...ys), max: Math.max(...ys), ymin: Math.min(...g.pts.map(p => p[1])), ymax: Math.max(...g.pts.map(p => p[1])),
  passe: g.pts.every(p => d.includes(p[0] + "," + p[1])) }));"""
    r = subprocess.run([NODE, "--input-type=module", "-e", code], cwd=FE, capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    o = json.loads(r.stdout)
    assert o["n"] == 6 and o["passe"]                                         # chaque point réel, aucun ajouté
    assert o["min"] >= o["ymin"] - 1e-6 and o["max"] <= o["ymax"] + 1e-6     # aucun sommet ni creux inventé


def test_frontend_accueil_portefeuilles():
    js = (FE / "app.js").read_text()
    assert "api(`/api/portefeuilles?periode=" in js and "api(`/api/portfolio/courbe" not in js.split("async accueil()")[1].split("async ")[0]
    assert "fictifs et indépendants" in js and "Capital initial cumulé" in js and "async portefeuilles()" in js
    for k in ("Capital disponible", "Montant investi", "Gains et pertes", "Cryptomonnaies détenues", "Historique des transactions", "Stratégie", "Démarrage"):
        assert k in js, k
    ui = (FE / "ui.js").read_text()
    assert '["1h", "1H"], ["24h", "24H"], ["7j", "7J"], ["1m", "1M"], ["max", "MAX"]' in ui
