"""PATCH 17 (P0) — application bloquée sur les animations de chargement, graphiques indisponibles, données « périmées ».

Causes mesurées (scripts/banc_vps.py, scripts/mesure_graphiques.py, scripts/scenarios_pwa_vps.cjs) et verrouillées ici :
1. courbe du capital : jointure quadratique (13 s sur 24 h, > 80 s sur 7 j avec 30 jours d'instantanés) ;
2. la lecture lente de l'API gardait la base d'affichage : le moteur attendait 10 s à CHAQUE publication puis
   échouait (« database is locked ») -> affichage figé, « données de marché périmées » alors que le moteur tournait ;
3. service des graphiques : demandes prioritaires lues seulement au début d'un cycle de 15 min ;
4. application : aucune limite de durée des requêtes, accueil « tout ou rien », graphique à recharger à la main.
"""
from __future__ import annotations

import asyncio
import sqlite3
import time
from pathlib import Path

import pytest

from backend.storage.channels import PUBLICATION_ATTENTE_MS, DisplayPublisher, ReadOnlyView
from backend.storage.db import Database
from tests.test_api import _publish_display, client, login  # noqa: F401  (fixture)

ROOT = Path(__file__).resolve().parents[1]
APP = (ROOT / "frontend/app.js").read_text()


# ------------------------------------------------------------------ 1. courbe du capital : coût linéaire, même résultat
def test_courbe_rapide_et_identique_a_la_reference(client):  # noqa: F811
    now = int(time.time() * 1000) // 60_000 * 60_000
    eng_db, pub = _publish_display(client.settings, now=now)
    with eng_db.tx() as c:   # 30 jours d'instantanés, un par minute (volume d'un serveur en service)
        c.executemany("INSERT OR IGNORE INTO equity_snapshots VALUES(?,?,?,?,?)",
                      [(now - i * 60_000, "simulation", f"{100 + i % 89 / 10:.2f}", "50", "50") for i in range(43_200)])
    pub.publish(force=True)
    login(client)
    for periode, duree in (("24h", 86_400_000), ("7j", 7 * 86_400_000)):
        t = time.perf_counter()
        r = client.get(f"/api/portfolio/courbe?periode={periode}").json()
        assert time.perf_counter() - t < 2.0, periode          # avant : 13 s (24 h) et plus de 80 s (7 j)
        # référence indépendante : le DERNIER instantané réel de chaque intervalle
        snaps = eng_db.q("SELECT ts, equity_eur FROM equity_snapshots WHERE mode='simulation' AND ts>=? ORDER BY ts",
                         (r["debut_ms"],))
        dernier: dict[int, tuple[int, str]] = {}
        for s in snaps:
            dernier[int(s["ts"]) // r["intervalle_ms"]] = (int(s["ts"]), str(s["equity_eur"]))
        attendu = sorted(dernier.values())
        assert [(p["t"], p["v"]) for p in r["points"]] == attendu, periode
        assert r["debut_ms"] >= now - duree - 120_000


def test_accueil_portefeuilles_rapide_avec_historique_long(client):  # noqa: F811
    now = int(time.time() * 1000)
    eng_db, pub = _publish_display(client.settings, now=now)
    with eng_db.tx() as c:
        c.executemany("INSERT OR IGNORE INTO equity_snapshots VALUES(?,?,?,?,?)",
                      [(now - i * 60_000, "simulation", "100", "50", "50") for i in range(43_200)])
    pub.publish(force=True)
    login(client)
    for per in ("1h", "24h", "7j", "1m", "max"):
        t = time.perf_counter()
        assert client.get(f"/api/portefeuilles?periode={per}").status_code == 200
        assert time.perf_counter() - t < 2.0, per


# ------------------------------------------------------------------ 2. le moteur n'attend plus l'API ; l'API borne ses lectures
def test_publication_ne_bloque_jamais_le_moteur(tmp_path):
    src = Database(tmp_path / "engine.db")
    src.kv_set("engine_heartbeat", {"ts": 1}, 1)
    pub = DisplayPublisher(src, tmp_path / "affichage.db", lambda: 1)
    pub.publish(force=True)
    lecteur = sqlite3.connect(f"file:{tmp_path / 'affichage.db'}?mode=ro", uri=True, isolation_level=None)
    lecteur.execute("BEGIN")
    lecteur.execute("SELECT * FROM kv").fetchall()      # verrou de lecture tenu (requête lente de l'API)
    t = time.perf_counter()
    with pytest.raises(sqlite3.OperationalError):
        pub.publish(force=True)
    attente = time.perf_counter() - t
    assert attente < 1.5 and PUBLICATION_ATTENTE_MS <= 500     # avant : 10 s d'arrêt de la boucle du moteur
    lecteur.execute("COMMIT")
    pub.publish(force=True)                                 # la publication suivante passe


def test_lecture_trop_longue_interrompue(tmp_path):
    Database(tmp_path / "a.db").kv_set("x", 1, 1)
    vue = ReadOnlyView(tmp_path / "a.db", max_read_s=0.2)
    t = time.perf_counter()
    with pytest.raises(sqlite3.OperationalError, match="interrupt"):
        vue.q("WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n) SELECT COUNT(*) FROM n")
    assert time.perf_counter() - t < 2.0
    assert vue.kv_get("x") == 1                              # la vue reste utilisable


def test_api_renvoie_503_explicite_si_lecture_impossible(client, monkeypatch):  # noqa: F811
    _publish_display(client.settings, now=int(time.time() * 1000))
    login(client)
    vue = client.app.state.db

    def occupe(*_a, **_k):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(vue, "q", occupe)
    r = client.get("/api/markets")
    assert r.status_code == 503 and "nouvel essai automatique" in r.json()["error"]
    assert r.headers["Retry-After"] == "2"


# ------------------------------------------------------------------ 3. graphiques : demande prioritaire servie aussitôt
def test_demande_prioritaire_servie_pendant_un_cycle(tmp_path):
    from backend.graphiques import service
    from backend.graphiques.lecture import demander, servir
    from backend.graphiques.magasin import Magasin
    from scripts.mesure_graphiques import FauxPublic

    async def scenario() -> float | None:
        mag, dem = Magasin(tmp_path / "g"), tmp_path / "demandes"
        dem.mkdir()
        rest = FauxPublic(200, 0.01)
        tache = asyncio.create_task(service.cycle(rest, mag, dem, None, budget_s=600))
        await asyncio.sleep(1.0)                    # le service télécharge les premiers marchés
        demander(dem, "C199-EUR")                   # dernier de la liste
        t = time.monotonic()
        try:
            while time.monotonic() - t < 20:
                if servir(mag, dem, "C199-EUR", "4h")["disponible"]:
                    return time.monotonic() - t
                await asyncio.sleep(0.05)
            return None
        finally:
            tache.cancel()

    delai = asyncio.run(scenario())
    assert delai is not None and delai < 5.0        # avant : servi seulement après la fin du cycle (jusqu'à 15 min)


def test_services_secondaires_cedent_le_quota_ip_au_moteur():
    from backend.graphiques.service import RESERVE_QUOTA_IP
    from backend.market_data.bitvavo_rest import RateBudget

    assert RESERVE_QUOTA_IP >= 300 > RateBudget().reserve          # le moteur garde la plus petite réserve
    assert "rest.budget.reserve = 400" in (ROOT / "backend/laboratoire/service.py").read_text()
    assert "rest.budget.reserve = 300" in (ROOT / "backend/essai/direct.py").read_text()


# ------------------------------------------------------------------ 4. application : jamais de chargement infini
def test_requetes_bornees_dans_le_temps():
    assert "new AbortController()" in APP and "DELAI_REQUETE_MS = 15000" in APP
    assert "le serveur ne répond pas (délai dépassé)" in APP


def test_erreur_affichee_et_nouvel_essai_automatique():
    assert "Nouvel essai automatique dans ${dans} s" in APP
    assert "[2, 3, 5, 8][essaisErreur - 1]" in APP
    assert 'window.addEventListener("online"' in APP


def test_accueil_n_attend_pas_les_donnees_secondaires():
    assert "avecDelai(api(`/api/portefeuilles?periode=" in APP
    assert 'api("/api/markets").catch(' in APP and 'api("/api/incidents").catch(' in APP


def test_graphique_recharge_automatiquement_et_memoire():
    assert "attendreGraphique(m, u)" in APP and "setTimeout(tour, 2000)" in APP
    assert "const GCACHE = new Map()" in APP
    assert "Réessayer</button>" not in APP[APP.index("async graphique()"):APP.index("async actus()")]


def test_flux_direct_reconnecte_une_connexion_muette():
    d = (ROOT / "frontend/direct.js").read_text()
    assert "Date.now() - dernier > 35000" in d and 'window.addEventListener("online", enLigne)' in d


def test_service_worker_ne_laisse_pas_d_ecran_blanc():
    sw = (ROOT / "frontend/sw.js").read_text()
    assert "6000" in sw and 'caches.match(e.request, { ignoreSearch: true })' in sw
