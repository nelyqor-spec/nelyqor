#!/usr/bin/env python3
"""PATCH 18 — vérifie les COURBES contre le VRAI Bitvavo (API et WebSocket PUBLICS, aucune clé) : CI uniquement.

Chaîne complète de production, sans simulation :
  service des graphiques (WebSocket public : ticker, bougies, TRANSACTIONS ; rattrapage REST ; magasin long)
  -> vraie API (route /api/courbe et WebSocket /api/direct avec transactions) -> contrôles.

Contrôles, pour plusieurs cryptomonnaies (très liquides et peu liquides) et les 11 périodes :
- courbe disponible, points croissants dans le temps, dans la fenêtre demandée, période entièrement couverte ;
- résolution adaptée (transactions pour 1 à 15 min, bougies au-delà) ;
- dernier prix de la courbe = prix publié par Bitvavo (GET /ticker/price) à l'instant du contrôle (écart borné) ;
- temps réel : transactions poussées par le WebSocket de l'API, dans l'ordre, sans doublon ;
- changements rapides de période (mémoire courte) et ressources consommées (CPU, mémoire, écritures).
Code de sortie 1 si un contrôle échoue.

  python scripts/verifier_courbes_bitvavo.py --attente-s 150 --dossier /tmp/courbes
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import resource
import statistics
import sys
import threading
import time
from pathlib import Path

os.environ.setdefault("NELYQOR_ROLE", "lab")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.graphiques import service  # noqa: E402
from backend.graphiques.courbe import PERIODES  # noqa: E402
from backend.graphiques.direct import executer  # noqa: E402
from backend.graphiques.magasin import Magasin  # noqa: E402
from backend.market_data.bitvavo_rest import BitvavoREST  # noqa: E402

MDP = "verification-courbes-ci-1"
TOLERANCE = 0.005          # 0,5 % : le prix peut bouger entre la lecture de la courbe et celle du ticker


def flux_en_fond(racine: Path, dem: Path, arret: threading.Event) -> threading.Thread:
    """Service « graphiques » en direct (même code que la production) dans son propre fil d'exécution."""
    def fil() -> None:
        async def principal() -> None:
            rest = BitvavoREST()
            rest.budget.reserve = service.RESERVE_QUOTA_IP
            ev = asyncio.Event()
            t = asyncio.create_task(executer("wss://ws.bitvavo.com/v2/", rest, racine, dem, ev))
            while not arret.is_set():
                await asyncio.sleep(0.5)
            ev.set()
            t.cancel()
            await asyncio.gather(t, return_exceptions=True)
            await rest.aclose()
        asyncio.run(principal())
    th = threading.Thread(target=fil, daemon=True)
    th.start()
    return th


async def magasin_long(racine: Path, marches: list[str]) -> dict[str, int]:
    """Historique long (passe rapide du service : 1440 bougies par unité) pour les périodes 7 j à tout."""
    rest = BitvavoREST()
    rest.budget.reserve = service.RESERVE_QUOTA_IP
    mag, n = Magasin(racine), {}
    try:
        for m in marches:
            for u in service.ORDRE:
                r = await service.remplir(rest, mag, m, u, int(time.time() * 1000), budget_req=2)
                n[f"{m}/{u}"] = r["requetes"]
    finally:
        await rest.aclose()
    return n


async def prix_bitvavo(marches: list[str]) -> dict[str, float]:
    rest = BitvavoREST()
    try:
        out = {}
        for m in marches:
            r = await rest.request("GET", "/ticker/price", {"market": m})
            out[m] = float(r["price"])
        return out
    finally:
        await rest.aclose()


async def choisir_marches(n_liquides: int) -> list[str]:
    rest = BitvavoREST()
    try:
        vols = {t["market"]: float(t.get("volumeQuote") or 0) for t in await rest.ticker_24h()
                if str(t.get("market", "")).endswith("-EUR")}
    finally:
        await rest.aclose()
    tri = sorted(vols, key=lambda m: -vols[m])
    peu = [m for m in tri if 5_000 < vols[m] < 200_000][:1]           # un marché PEU liquide (mais actif)
    return list(dict.fromkeys(["BTC-EUR", "ETH-EUR", *tri[:n_liquides], *peu]))[:n_liquides + 2]


def principal(a: argparse.Namespace) -> int:
    from fastapi.testclient import TestClient

    from backend.api.app import create_app
    from backend.api.auth import AuthManager, hash_password
    from backend.core.config import Settings
    from backend.storage.channels import DisplayPublisher, open_command_writer
    from backend.storage.db import Database

    d = Path(a.dossier)
    racine, dem = d / "graphiques", d / "demandes"
    dem.mkdir(parents=True, exist_ok=True)
    marches = asyncio.run(choisir_marches(a.liquides))
    for m in marches:
        (dem / m).touch()                                       # graphiques « ouverts » dans l'application
    cpu0, t0 = time.process_time(), time.monotonic()
    arret = threading.Event()
    th = flux_en_fond(racine, dem, arret)
    req_long = asyncio.run(magasin_long(racine, marches))
    while time.monotonic() - t0 < a.attente_s:
        time.sleep(2)
        for m in marches:
            (dem / m).touch()
    # ------------------------------------------------------------------ vraie API sur les mêmes fichiers
    os.environ.update({"NELYQOR_GRAPHIQUES_DIR": str(racine), "NELYQOR_GRAPHIQUES_DEMANDES": str(dem),
                       "NELYQOR_DIRECT_INTERVALLE_S": "0.25"})
    s = Settings(db_path=d / "e.db", role="api", secrets_dir=d / "s", cookie_secure=False)
    DisplayPublisher(Database(s.db_path), s.display_file, lambda: 1).publish(force=True)
    open_command_writer(s.commands_file).close()
    c = TestClient(create_app(s, AuthManager(hash_password(MDP))))
    c.post("/api/login", json={"password": MDP}).raise_for_status()
    res: dict = {"marches": marches, "requetes_magasin_long": sum(req_long.values()), "periodes": {}, "ecarts_prix": {},
                 "anomalies": []}
    for m in marches:
        res["periodes"][m] = {}
        for per, (duree, resol) in PERIODES.items():
            t = time.perf_counter()
            r = c.get(f"/api/courbe/{m}?periode={per}").json()
            ms = round((time.perf_counter() - t) * 1000, 1)
            pts = r.get("points") or []
            ts = [p[0] for p in pts]
            ok = bool(r.get("disponible")) and ts == sorted(ts) and len(pts) >= 1
            if duree and pts:
                ok = ok and ts[0] >= r["debut_ms"] - 1 and r["debut_ms"] >= r["now_ms"] - duree - 1
            couvert = bool(r.get("couverture_complete"))
            if per != "tout" and not couvert:
                res["anomalies"].append(f"{m} {per} : période non entièrement couverte (depuis {r.get('debut_donnees_ms')})")
            if resol == "transactions" and not r.get("transactions"):
                res["anomalies"].append(f"{m} {per} : transactions non suivies")
            if not ok:
                res["anomalies"].append(f"{m} {per} : courbe invalide ({r.get('note')})")
            res["periodes"][m][per] = {"ok": ok, "points": len(pts), "resolution": r.get("resolution"), "ms": ms,
                                       "couverte": couvert, "variation_pct": r.get("variation_pct"),
                                       "en_retard": r.get("en_retard")}
    # dernier prix de la courbe vs ticker Bitvavo (lus au même moment)
    courbes = {m: c.get(f"/api/courbe/{m}?periode=1m").json() for m in marches}
    ref = asyncio.run(prix_bitvavo(marches))
    for m in marches:
        der = courbes[m].get("dernier")
        e = abs(der / ref[m] - 1) if der else None
        res["ecarts_prix"][m] = {"courbe": der, "bitvavo": ref[m], "ecart_pct": None if e is None else round(e * 100, 4),
                                 "age_ms": int(time.time() * 1000) - int(courbes[m].get("dernier_ms") or 0)}
        if e is None or e > TOLERANCE:
            res["anomalies"].append(f"{m} : dernier prix {der} ≠ Bitvavo {ref[m]}")
    # temps réel : transactions poussées par le WebSocket de l'API (BTC-EUR, 30 s)
    depuis = max(p[0] for p in courbes["BTC-EUR"]["points"])
    recues, messages, prix_vus = [], 0, set()
    ck = {"cookie": f"nq_session={c.cookies['nq_session']}"}
    with c.websocket_connect(f"/api/direct/BTC-EUR?unite=1m&transactions=1&depuis={depuis}", headers=ck) as ws:
        fin = time.monotonic() + a.direct_s
        while time.monotonic() < fin:
            msg = ws.receive_json()
            messages += 1
            recues += msg.get("transactions") or []
            if msg.get("prix"):
                prix_vus.add(msg["prix"])
    tsr = [x[0] for x in recues]
    res["direct"] = {"messages": messages, "transactions_poussees": len(recues), "prix_distincts": len(prix_vus),
                     "ordre_croissant": tsr == sorted(tsr), "anterieures_au_depart": sum(1 for t in tsr if t <= depuis)}
    if not recues or tsr != sorted(tsr) or res["direct"]["anterieures_au_depart"]:
        res["anomalies"].append("temps réel : transactions non poussées, désordonnées ou en double")
    # changements rapides de période : 5 tours des 11 périodes (mémoire courte partagée)
    lat = []
    for _ in range(5):
        for per in PERIODES:
            t = time.perf_counter()
            assert c.get(f"/api/courbe/BTC-EUR?periode={per}").status_code == 200
            lat.append((time.perf_counter() - t) * 1000)
    lat.sort()
    res["changements_rapides_ms"] = {"n": len(lat), "median": round(statistics.median(lat), 1),
                                     "p95": round(lat[int(len(lat) * 0.95)], 1), "max": round(lat[-1], 1)}
    arret.set()
    th.join(timeout=10)
    taille = sum(f.stat().st_size for f in racine.rglob("*.json"))
    res["ressources"] = {"duree_s": round(time.monotonic() - t0), "cpu_s": round(time.process_time() - cpu0, 1),
                         "cpu_pct_moyen": round((time.process_time() - cpu0) / (time.monotonic() - t0) * 100, 1),
                         "memoire_max_mo": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024),
                         "fichiers_mo": round(taille / 1e6, 2),
                         "transactions_json_ko": {m: round((racine / m / "transactions.json").stat().st_size / 1024, 1)
                                                  for m in marches if (racine / m / "transactions.json").exists()}}
    print(json.dumps(res, ensure_ascii=False, indent=1))
    ok = not res["anomalies"]
    print("COURBES", "DEMONTREES" if ok else "NON DEMONTREES")
    return 0 if ok else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--attente-s", type=float, default=150)
    ap.add_argument("--direct-s", type=float, default=30)
    ap.add_argument("--liquides", type=int, default=3)
    ap.add_argument("--dossier", default="courbes_bitvavo")
    return principal(ap.parse_args())


if __name__ == "__main__":
    raise SystemExit(main())
