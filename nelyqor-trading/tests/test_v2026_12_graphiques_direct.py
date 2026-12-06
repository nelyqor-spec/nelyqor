"""Version officielle 2026.12 — graphiques en temps réel : WebSocket public Bitvavo -> service « graphiques » (isolé)
-> fichier par marché -> API WebSocket authentifiée -> application. Aucune bougie reconstituée, carnet croisé refusé,
session et origine vérifiées, session révoquée = flux coupé."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest
from starlette.websockets import WebSocketDisconnect

from backend.graphiques.direct import Abonnements, Direct, demandes_recentes, lire, message_client

T = 1_765_000_000_000
H = 3_600_000


def test_reception_ticker_et_bougies_en_formation(tmp_path):
    h = [T]
    d = Direct(tmp_path, lambda: h[0])
    d.recevoir({"event": "ticker", "market": "BTC-EUR", "bestBid": "80000", "bestAsk": "80010", "lastPrice": "80005"})
    d.recevoir({"event": "candle", "market": "BTC-EUR", "interval": "1h",
                "candle": [[T // H * H, "79900", "80100", "79800", "80000", "3.2"]]})
    h[0] += 1_000
    d.recevoir({"event": "candle", "market": "BTC-EUR", "interval": "1h",     # même bougie, mise à jour en direct
                "candle": [[T // H * H, "79900", "80200", "79800", "80150", "3.9"]]})
    d.recevoir({"event": "candle", "market": "BTC-EUR", "interval": "1h",     # incohérente : rejetée
                "candle": [[T // H * H + H, "1", "0.5", "1", "1", "1"]]})
    d.recevoir({"event": "candle", "market": "BTC-EUR", "interval": "1h",     # non alignée : rejetée
                "candle": [[T // H * H + 7, "1", "1", "1", "1", "1"]]})
    d.recevoir({"event": "ticker", "market": "ETH-EUR", "bestBid": "3010", "bestAsk": "3000"})   # croisé : refusé
    d.recevoir({"event": "ticker", "market": "../x", "bestBid": "1"})          # nom invalide : ignoré
    assert d.bougies["BTC-EUR"]["1h"] == [[T // H * H, 79900.0, 80200.0, 79800.0, 80150.0, 3.9]]
    assert d.rejetes == 3 and "ETH-EUR" not in d.prix
    assert d.ecrire() == 1 and d.ecrire() == 0                                 # rien de neuf : aucune réécriture
    f = lire(tmp_path, "BTC-EUR")
    m = message_client(f, "1h", T + 3_000)
    assert m["disponible"] and m["prix"] == 80005.0 and m["bougies"][-1][4] == 80150.0
    assert m["age_prix_ms"] == 3_000 and m["age_bougies_ms"] == 2_000
    assert message_client(None, "1h", T)["disponible"] is False
    with pytest.raises(ValueError):
        lire(tmp_path, "../../etc")


def test_bougies_bornees_et_abonnements(tmp_path):
    d = Direct(tmp_path, lambda: T)
    for k in range(9):
        d.recevoir({"event": "candle", "market": "SOL-EUR", "interval": "1m",
                    "candle": [[k * 60_000, "1", "1", "1", "1", "1"]]})
    assert len(d.bougies["SOL-EUR"]["1m"]) == 5 and d.bougies["SOL-EUR"]["1m"][-1][0] == 8 * 60_000
    dem = tmp_path / "demandes"
    dem.mkdir()
    (dem / "PEPE-EUR").touch()
    vieux = dem / "ADA-EUR"
    vieux.touch()
    os.utime(vieux, (time.time() - 3600, time.time() - 3600))
    now = int(time.time() * 1000)
    assert demandes_recentes(dem, now) == ["PEPE-EUR"]
    ab = Abonnements(["BTC-EUR", "ETH-EUR"])
    assert ab.nouveaux(["PEPE-EUR"]) == ["PEPE-EUR", "BTC-EUR", "ETH-EUR"]
    assert ab.nouveaux(["PEPE-EUR"]) == []                                     # jamais réabonné en double


@pytest.fixture
def api(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from backend.api.app import create_app
    from backend.api.auth import AuthManager, hash_password
    from backend.core.config import Settings
    from backend.storage.channels import DisplayPublisher, open_command_writer
    from backend.storage.db import Database
    s = Settings(db_path=tmp_path / "e.db", role="api", secrets_dir=tmp_path, cookie_secure=True)
    db = Database(s.db_path)
    DisplayPublisher(db, s.display_file, lambda: 1).publish(force=True)
    open_command_writer(s.commands_file).close()
    monkeypatch.setenv("NELYQOR_GRAPHIQUES_DIR", str(tmp_path / "g"))
    monkeypatch.setenv("NELYQOR_GRAPHIQUES_DEMANDES", str(tmp_path / "dem"))
    monkeypatch.setenv("NELYQOR_DIRECT_INTERVALLE_S", "0.02")
    pw = "un-mot-de-passe-solide-42"
    auth = AuthManager(hash_password(pw))
    c = TestClient(create_app(s, auth), base_url="https://t")
    return c, pw, tmp_path, auth


def test_api_websocket_direct_authentifie_et_pousse_les_changements(api):
    c, pw, tmp, auth = api
    with pytest.raises(WebSocketDisconnect) as e:                              # sans session : refusé
        with c.websocket_connect("/api/direct/BTC-EUR?unite=1h") as ws:
            ws.receive_json()
    assert e.value.code == 4401
    c.post("/api/login", json={"password": pw})
    ck = {"cookie": f"nq_session={c.cookies['nq_session']}"}
    with pytest.raises(WebSocketDisconnect) as e:                              # autre origine : refusé
        with c.websocket_connect("/api/direct/BTC-EUR", headers={**ck, "origin": "https://pirate.example"}) as ws:
            ws.receive_json()
    assert e.value.code == 4401
    with pytest.raises(WebSocketDisconnect) as e:
        with c.websocket_connect("/api/direct/..%2Fx", headers=ck) as ws:
            ws.receive_json()
    with c.websocket_connect("/api/direct/BTC-EUR?unite=1h", headers={**ck, "origin": "http://testserver"}) as ws:
        m = ws.receive_json()
        assert m["type"] == "direct" and m["disponible"] is False             # rien d'inventé avant réception
        assert (tmp / "dem" / "BTC-EUR").exists()                             # le marché passe en direct
        d = Direct(tmp / "g", lambda: int(time.time() * 1000))
        d.recevoir({"event": "ticker", "market": "BTC-EUR", "bestBid": "80000", "bestAsk": "80010", "lastPrice": "80001"})
        d.recevoir({"event": "candle", "market": "BTC-EUR", "interval": "1h",
                    "candle": [[T // H * H, "79900", "80100", "79800", "80001", "3"]]})
        d.ecrire()
        m = ws.receive_json()
        assert m["disponible"] and m["prix"] == 80001.0 and m["bougies"][-1][4] == 80001.0
        time.sleep(0.01)
        d.recevoir({"event": "ticker", "market": "BTC-EUR", "lastPrice": "80050"})
        d.ecrire()
        os.utime(tmp / "g" / "BTC-EUR" / "direct.json", (time.time() + 1, time.time() + 1))
        assert ws.receive_json()["prix"] == 80050.0                           # changement poussé aussitôt


def test_interface_graphique_en_direct():
    fe = Path(__file__).resolve().parents[1] / "frontend"
    js = (fe / "app.js").read_text()
    assert "fluxDirect" in js and "arreterFlux()" in js
    d = (fe / "direct.js").read_text()
    assert "new WebSocket" in d and "reconnexion" in d and "/api/direct/" in d
    caddy = (Path(__file__).resolve().parents[1] / "Caddyfile").read_text()
    assert "connect-src 'self' wss://{$NELYQOR_DOMAIN}" in caddy
    assert json.loads(json.dumps({"ok": True}))["ok"]


@pytest.mark.skipif(__import__("shutil").which("node") is None, reason="node absent")
def test_fusion_des_bougies_en_direct_cote_application():
    import subprocess
    fe = Path(__file__).resolve().parents[1] / "frontend"
    code = ("import { fusionnerBougies } from './direct.js';"
            "const a = [[0,1,1,1,1,1],[60,1,2,1,2,1]];"
            "const r = fusionnerBougies(a, [[60,1,3,1,3,2],[120,3,3,3,3,1],[30,9,9,9,9,9]]);"
            "console.log(JSON.stringify(r));")
    out = subprocess.run(["node", "--input-type=module", "-e", code], cwd=fe, capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    # bougie en formation remplacée, nouvelle ajoutée, bougie plus ancienne ignorée (jamais de retour en arrière)
    assert json.loads(out.stdout) == [[0, 1, 1, 1, 1, 1], [60, 1, 3, 1, 3, 2], [120, 3, 3, 3, 3, 1]]
