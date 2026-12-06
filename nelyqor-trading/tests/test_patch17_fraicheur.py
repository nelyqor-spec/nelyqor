"""PATCH 17 — « Données de marché périmées » alors que le moteur est actif : causes réelles et distinction
moteur vivant / flux temps réel / données réellement fraîches."""
from __future__ import annotations

import time

import httpx
import pytest

from backend.core.clock import FakeClock
from tests.test_api import _publish_display, client, login  # noqa: F401  (fixture)
from tests.test_resilience import make_engine


class _Bouge:
    """Carnets qui changent à chaque lecture (un vrai marché) : évite le « flux figé » artificiel du faux Bitvavo."""

    def __init__(self, pub):
        self.pub, self.n = pub, 0
        orig = pub.ticker_book

        async def tb():
            self.n += 1
            return [{**b, "bidSize": str(2 + self.n % 5)} for b in await orig()]
        pub.ticker_book = tb


async def test_long_chargement_des_bougies_garde_les_prix_frais(tmp_path):
    """Cause n° 1 : pendant la relecture des bougies (réseau, jusqu'à 70 marchés), les carnets n'étaient plus relus ;
    la vigie publiait data_ok=false après 15 s. Ils sont désormais relus au plus toutes les 5 s pendant ce travail."""
    clock = FakeClock(1_770_000_000_000)
    eng, db = make_engine(tmp_path, clock)
    _Bouge(eng.rest)
    orig = eng.rest.candles

    async def lent(*a, **k):
        clock.advance(9_000)  # chaque requête de bougies « dure » 9 s (Bitvavo lent, tentatives)
        return await orig(*a, **k)
    await eng.step()
    eng.rest.candles = lent
    lectures = []
    for _ in range(4):
        await eng.refresh_candles(["BTC-EUR", "ETH-EUR", "BTC-EUR", "ETH-EUR"])  # 36 s de relecture
        eng._last_hb_ms = 0
        eng.vigil_once()  # la vigie publie pendant / juste après ce long travail
        lectures.append(db.kv_get("engine_heartbeat")["data_ok"])
    assert all(lectures), lectures
    assert clock.now_ms() - eng.last_data_ms <= eng.limits.max_stale_ms


async def test_un_marche_en_echec_ne_fait_plus_echouer_tout_le_cycle(tmp_path):
    """Cause n° 2 : un seul marché en échec (retiré, 404, 429 après tentatives) faisait échouer le cycle de décision
    entier, réessayé toutes les 5 s, avec un faux « données périmées » puis la pause après 5 échecs."""
    clock = FakeClock(1_770_000_000_000)
    eng, db = make_engine(tmp_path, clock)
    orig = eng.rest.candles

    async def candles(market, *a, **k):
        if market == "ETH-EUR":
            raise httpx.HTTPStatusError("404", request=httpx.Request("GET", "https://x"),
                                        response=httpx.Response(404))
        return await orig(market, *a, **k)
    eng.rest.candles = candles
    await eng.step()  # ne lève pas
    assert eng.derniere_erreur is None and eng.erreurs_bougies >= 1
    assert "ETH-EUR" not in eng.candles and "BTC-EUR" in eng.candles  # aucune décision sur ETH, BTC décidé
    hb = db.kv_get("engine_heartbeat")
    assert hb["data_ok"] is True and hb["erreurs_bougies"] >= 1
    assert db.one("SELECT COUNT(*) n FROM candles WHERE market='ETH-EUR'")["n"] == 0


async def test_tous_les_marches_en_echec_remonte_comme_avant(tmp_path):
    clock = FakeClock(1_770_000_000_000)
    eng, _ = make_engine(tmp_path, clock)

    async def candles(*a, **k):
        raise httpx.ConnectError("coupé")
    eng.rest.candles = candles
    with pytest.raises(httpx.ConnectError):
        await eng.step()
    assert eng.derniere_erreur["type"] == "ConnectError"


async def test_erreur_de_calcul_n_est_pas_une_donnee_perimee(tmp_path):
    """Cause n° 3 : `idle_tick` publiait data_ok=false après TOUTE erreur, même avec des prix reçus à l'instant."""
    clock = FakeClock(1_770_000_000_000)
    eng, db = make_engine(tmp_path, clock)

    async def boum():
        raise ZeroDivisionError("bogue de calcul simulé")
    eng.decide = boum
    with pytest.raises(ZeroDivisionError):
        await eng.step()
    await eng.idle_tick()
    hb = db.kv_get("engine_heartbeat")
    assert hb["data_ok"] is True
    assert hb["derniere_erreur"]["type"] == "ZeroDivisionError"
    assert "bogue" not in str(hb)  # type seulement : jamais le message (il pourrait contenir un secret)


async def test_carnets_en_echec_toujours_perimes(tmp_path):
    """La vraie panne reste signalée : coupure réseau -> data_ok=false immédiatement, même au battement suivant."""
    clock = FakeClock(1_770_000_000_000)
    eng, db = make_engine(tmp_path, clock)
    await eng.step()
    eng.rest.fail = True
    clock.advance(5_000)
    with pytest.raises(httpx.ConnectError):
        await eng.step()
    await eng.idle_tick()
    hb = db.kv_get("engine_heartbeat")
    assert hb["data_ok"] is False and hb["carnets_en_echec"] is True
    eng.rest.fail = False
    clock.advance(5_000)
    await eng.step()
    hb = db.kv_get("engine_heartbeat")
    assert hb["data_ok"] is True and hb["carnets_en_echec"] is False


# ------------------------------------------------------------------ API : trois états distincts
def _hb(now, **k):
    return {"ts": now - 2_000, "mode": "simulation", "data_ok": True, "last_data_ms": now - 3_000,
            "max_stale_ms": 15_000, "boucle_figee": False, "carnets_en_echec": False, "flux_fige": False,
            "flux_ws": {"connecte": True, "vivant": True, "marches": 12, "dernier_message_age_ms": 400,
                        "reconnexions": 1}, **k}


@pytest.mark.parametrize(("kv", "etat"), [
    ({}, "fraiches"),
    ({"carnets_en_echec": True, "data_ok": False}, "carnets_en_echec"),
    ({"flux_fige": True, "data_ok": False}, "flux_fige"),
    ({"last_data_ms_rel": -60_000}, "perimees"),
    ({"ts_rel": -200_000}, "moteur_silencieux"),
])
def test_status_distingue_moteur_flux_et_fraicheur(client, kv, etat):  # noqa: F811
    now = int(time.time() * 1000)
    hb = _hb(now)
    if "last_data_ms_rel" in kv:
        hb["last_data_ms"] = now + kv.pop("last_data_ms_rel")
    if "ts_rel" in kv:
        hb["ts"] = now + kv.pop("ts_rel")
    hb.update(kv)
    eng_db, _ = _publish_display(client.settings, now=now, engine_heartbeat=hb)
    login(client)
    st = client.get("/api/status").json()
    assert st["etat_donnees"] == etat
    assert st["donnees_fraiches"] is (etat == "fraiches")
    assert st["moteur_perime"] is (etat != "fraiches")
    assert st["moteur_vivant"] is (etat != "moteur_silencieux")
    if etat == "fraiches":
        assert st["flux_temps_reel"]["connecte"] is True and st["donnees_age_s"] < 15


def test_status_erreur_de_boucle_separee_des_donnees(client):  # noqa: F811
    now = int(time.time() * 1000)
    _publish_display(client.settings, now=now,
                     engine_heartbeat=_hb(now, derniere_erreur={"type": "KeyError", "ms": now - 1_000}))
    login(client)
    st = client.get("/api/status").json()
    assert st["donnees_fraiches"] is True and st["moteur_perime"] is False
    assert st["derniere_erreur"]["type"] == "KeyError"
