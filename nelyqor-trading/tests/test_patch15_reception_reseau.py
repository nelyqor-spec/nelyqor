"""Rejeu du vrai point d'entrée de l'observateur, REST et KV remplacés par des doubles."""
import asyncio
from copy import deepcopy
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from backend.core.clock import FakeClock
from backend.core.config import HardLimits
from backend.portfolio.observation import ObservateurHorizons
from backend.runner import Engine

M = "FICTIF-EUR"
H = 3_600_000
Q = H // 4
T = int(datetime(2026, 12, 4, 18, 0, tzinfo=UTC).timestamp() * 1000)


def ancien():
    return [[t, 100, 100.5, 99.5, 100, 100] for t in range(T - 400*Q, T-Q, Q)]


def signal():
    return [T-Q, 100, 102.2, 99.5, 102, 400]


class RestFictif:
    def __init__(self):
        self.appel = asyncio.Event()
        self.reponse = asyncio.Event()
        self.lignes = []

    async def candles(self, mk, iv, limit):
        assert mk == M and limit == 400
        if iv != "15m":
            return []
        self.appel.set()
        await self.reponse.wait()
        return self.lignes


class FauxKv:
    def __init__(self, clock):
        self.valeur = None
        self.ecritures = []
        self.clock = clock

    def kv_get(self, cle, defaut):
        assert cle == "observation_horizons"
        return deepcopy(self.valeur if self.valeur is not None else defaut)

    def kv_set(self, cle, valeur, timestamp):
        assert cle == "observation_horizons"
        self.valeur = deepcopy(valeur)
        self.ecritures.append((self.clock.now_ms(), timestamp, self.valeur))


@pytest.mark.asyncio
@pytest.mark.parametrize(("retard", "entree"), [(0, T), (180_000, T+Q), (960_000, T+2*Q)])
async def test_quand_le_reseau_livre_le_signal(retard, entree):
    clock = FakeClock(T)
    obs = ObservateurHorizons(HardLimits.load())
    rest = RestFictif()
    db = FauxKv(clock)

    async def jamais_ordre(*_):
        pytest.fail("aucune stratégie autorisée, aucun ordre ni proposition attendue")

    eng = SimpleNamespace(clock=clock, _obs=lambda: obs, rest=rest, candles={},
                          states={M: SimpleNamespace(quote_volume_24h=5e6, best_bid=99.99, best_ask=100.01)},
                          db=db, _entree_horizon=jamais_ordre)
    task = asyncio.create_task(Engine.observer_horizons(eng))
    await asyncio.wait_for(rest.appel.wait(), timeout=1)
    assert db.ecritures == [] and not task.done()
    if retard >= 180_000:
        clock.advance(120_000)
        await asyncio.sleep(0)
        assert db.ecritures == [] and obs.donnees(M, None) == {}
        clock.advance(retard-120_000)
    rest.lignes = [*ancien(), signal(), [T, 102, 1000, 100, 900, 1_000_000]]
    rest.reponse.set()
    await asyncio.wait_for(task, timeout=1)
    publication, borne_db, etat = db.ecritures[0]
    assert len(db.ecritures) == 1 and publication == T+retard
    assert borne_db == T  # marqueur de début historique dans KV, pas une heure de réception
    assert etat["derniere_analyse"]["ts"] == T
    assert [o["ts_signal"] for o in etat["observees"]] == [T-Q]
    premier = etat["observees"][0]
    assert premier["ts_obs"] == T+retard
    assert premier["issue"] is None
    assert obs.donnees(M, None)["15m"].index[-1] == T-Q
    assert etat["derniere_analyse"]["terminee_ms"] == T+retard
    assert etat["derniere_analyse"]["marches"][M]["observation_ms"] == T+retard
    # Bougies suivantes avec un stop observé, fournies seulement à l'heure suivante.
    clock.advance(H-retard)
    rest.lignes = [*ancien(), signal(), *[[t, 102, 103, 50, 51, 100] for t in range(T, T+H, Q)]]
    await asyncio.wait_for(Engine.observer_horizons(eng), timeout=1)
    dernier = db.valeur["observees"][0]
    assert dernier["ts_obs"] == T+retard
    assert dernier["issue"]["ts_bougie_entree"] == entree
    assert sum(a["n"] for a in db.valeur["apprentissage"].values()) == 1

    # Une révision ultérieure cohérente peut être lue mais ne réécrit pas le journal réglé.
    clock.advance(H)
    rest.lignes = [*ancien(), [T-Q, 100, 101, 99, 100, 100],
                   *[[t, 102, 103, 70, 71, 100] for t in range(T, T+2*H, Q)]]
    await asyncio.wait_for(Engine.observer_horizons(eng), timeout=1)
    assert db.valeur["observees"][0] == dernier
    assert sum(a["n"] for a in db.valeur["apprentissage"].values()) == 1


@pytest.mark.parametrize("ancien_format", [True, False])
def test_api_distingue_borne_et_fin_sans_inventer_ancien_horodatage(tmp_path, ancien_format):
    from backend.api.app import create_app
    from backend.api.auth import AuthManager, hash_password
    from backend.core.config import Settings

    client_type = pytest.importorskip("fastapi.testclient").TestClient
    analyse = {"ts": T, "marches": {M: {"conclusion": "aucun ordre"}}, "duree_s": .2}
    if not ancien_format:
        analyse["terminee_ms"] = T+180_000
        analyse["marches"][M]["observation_ms"] = T+179_000

    def kv_get(cle):
        assert cle == "observation_horizons"
        return {"derniere_analyse": analyse}

    settings = Settings(db_path=tmp_path/"engine.db", role="api", secrets_dir=tmp_path, cookie_secure=True)
    mot_test = "fixture-locale-uniquement"
    app = create_app(settings, AuthManager(hash_password(mot_test)), display=SimpleNamespace(kv_get=kv_get))
    with client_type(app, base_url="https://test") as client:
        assert client.get("/api/ia/recherche").status_code == 401
        assert client.post("/api/login", json={"password": mot_test}).status_code == 200
        r = client.get("/api/ia/recherche")
        assert r.status_code == 200
    a = r.json()["analyse"]
    assert a["ts"] == T and a["terminee_ms"] == analyse.get("terminee_ms")
    assert a["marches"][M]["observation_ms"] == analyse["marches"][M].get("observation_ms")
