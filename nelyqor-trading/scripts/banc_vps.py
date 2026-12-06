#!/usr/bin/env python3
"""PATCH 17 (P0) — banc « proche du VPS » : moteur principal EN TEMPS RÉEL (univers synthétique, latence réseau
simulée, aucune clé, aucun ordre) + VRAIE API (uvicorn, processus séparé, même base d'affichage) + magasin des
graphiques, puis mesure de CHAQUE route utilisée par les onglets, seule et en charge (plusieurs clients simultanés),
pendant que le moteur publie son affichage.

  python scripts/banc_vps.py moteur  --dossier D [--marches 120] [--latence-ms 120] [--jours 30]
  python scripts/banc_vps.py api     --dossier D --port 8811
  python scripts/banc_vps.py mesurer --port 8811 [--duree 60] [--clients 4]

Le dossier D est jetable (bases SQLite de test). Rien n'est envoyé à Bitvavo.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import sys
import threading
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

MDP = "banc-vps-mot-de-passe-42"
ROUTES_ONGLETS = {
    "accueil": ["/api/status", "/api/portfolio", "/api/portefeuilles?periode=7j", "/api/markets", "/api/incidents",
                "/api/historique?portefeuille=principal"],
    "marches": ["/api/markets"],
    "graphique": ["/api/graphique/BTC-EUR?unite=4h&n=500", "/api/graphique/BTC-EUR?unite=15m&n=500",
                  "/api/graphique/BTC-EUR?unite=1d&n=500"],
    "actus": ["/api/actualites"],
    "strategies": ["/api/strategies", "/api/ia/recherche", "/api/essai", "/api/robot"],
    "ia": ["/api/robot", "/api/laboratoire", "/api/radar"],
    "reglages": ["/api/compte", "/api/mises_a_jour", "/api/diagnostic", "/api/orders", "/api/flows"],
}


def _settings(d: Path, role: str):  # noqa: ANN202
    from backend.core.config import Settings

    os.environ.update({"NELYQOR_DB": str(d / "engine.db"), "NELYQOR_COMMANDS_DB": str(d / "commandes.db"),
                       "NELYQOR_DISPLAY_DB": str(d / "affichage.db"), "NELYQOR_API_DB": str(d / "api.db"),
                       "NELYQOR_GRAPHIQUES_DIR": str(d / "graphiques"),
                       "NELYQOR_GRAPHIQUES_DEMANDES": str(d / "demandes"), "NELYQOR_ESSAI_DIR": str(d / "essai"),
                       "NELYQOR_COOKIE_SECURE": "false", "NELYQOR_ROLE": role})
    return Settings(role=role, secrets_dir=d / "secrets")


def semer(db, jours: int, now: int) -> None:  # noqa: ANN001
    """Historique au volume d'un serveur en service depuis `jours` jours (instantanés 1/min, décisions, opportunités)."""
    with db.tx() as c:
        c.executemany("INSERT OR IGNORE INTO equity_snapshots VALUES(?,?,?,?,?)",
                      [(now - i * 60_000, "simulation", f"{100 + (i % 97) / 50:.4f}", "60", "40")
                       for i in range(jours * 1440, 0, -1)])
        c.executemany("INSERT OR IGNORE INTO decisions VALUES(?,?,?,?,?,?,?,?,?,?)",
                      [(uuid.uuid4().hex, now - i * 30_000, "simulation", f"M{i % 120}-EUR", "tendance",
                        "acheter" if i % 50 == 0 else "rien", int(i % 50 == 0), '["raison"]', '{"x": 1}', 0)
                       for i in range(min(jours, 14) * 2880, 0, -1)])
        c.executemany("INSERT OR IGNORE INTO opportunites(id,ts,marche,origine,statut,mode,score,conditions,raisons,"
                      "maj_ms) VALUES(?,?,?,?,?,?,?,?,?,?)",
                      [(uuid.uuid4().hex, now - i * 60_000, f"M{i % 120}-EUR",
                        "adaptatif/500" if i % 7 == 0 else "radar", "observee", "simulation", 0.5, "{}", "[]", now)
                       for i in range(jours * 300, 0, -1)])


async def moteur(a: argparse.Namespace) -> None:
    from mesure_moteur import Horloge, PubLent

    from backend.runner import Engine
    from backend.storage.db import Database

    d = Path(a.dossier)
    d.mkdir(parents=True, exist_ok=True)
    s = _settings(d, "engine")
    clock = Horloge(int(time.time() * 1000))
    db = Database(s.db_path)
    if a.jours and not db.one("SELECT 1 x FROM equity_snapshots LIMIT 1"):
        semer(db, a.jours, clock.now_ms())
    eng = Engine(s, db, PubLent(clock, a.marches, a.latence_ms / 1000), clock)
    eng.start()
    asyncio.create_task(eng.vigil())  # noqa: RUF006
    journal = d / "moteur_cycles.jsonl"
    while True:
        t = time.perf_counter()
        try:
            await eng.step()
            ok = True
        except Exception as e:  # noqa: BLE001
            ok = repr(e)
        with journal.open("a") as f:
            f.write(json.dumps({"ts": int(time.time() * 1000), "duree_s": round(time.perf_counter() - t, 3),
                                "ok": ok}) + "\n")
        await eng.attendre_cycle(5)


def api(a: argparse.Namespace) -> None:
    import uvicorn

    from backend.api.app import create_app
    from backend.api.auth import AuthManager, hash_password

    d = Path(a.dossier)
    s = _settings(d, "api")
    (d / "demandes").mkdir(parents=True, exist_ok=True)
    f = d / "empreinte_mdp"           # même empreinte à chaque redémarrage (comme le secret du serveur)
    if not f.exists():
        f.write_text(hash_password(MDP))
    app = create_app(s, AuthManager(f.read_text()))
    uvicorn.run(app, host="127.0.0.1", port=a.port, log_level="warning")


def mesurer(a: argparse.Namespace) -> dict:
    import httpx

    base = f"http://127.0.0.1:{a.port}"
    c0 = httpx.Client(base_url=base, timeout=a.delai)
    r = c0.post("/api/login", json={"password": MDP})
    r.raise_for_status()
    cookies = dict(c0.cookies)
    res: dict = {"seul": {}, "charge": {}}
    # 1) chaque route seule (3 essais, médiane)
    for onglet, routes in ROUTES_ONGLETS.items():
        for p in routes:
            ts, st, n = [], None, 0
            for _ in range(3):
                t = time.perf_counter()
                try:
                    rr = c0.get(p)
                    st, n = rr.status_code, len(rr.content)
                except httpx.TimeoutException:
                    st = f"aucune réponse en {a.delai:.0f} s"
                ts.append(time.perf_counter() - t)
                if not isinstance(st, int):
                    break                       # inutile d'empiler d'autres requêtes bloquées
            res["seul"][p] = {"onglet": onglet, "ms": round(statistics.median(ts) * 1000), "http": st, "octets": n}
    # 2) en charge : `clients` utilisateurs qui parcourent tous les onglets en boucle pendant `duree` s
    lat: dict[str, list[float]] = {}
    erreurs: list[str] = []
    fin = time.monotonic() + a.duree

    def utilisateur() -> None:
        c = httpx.Client(base_url=base, timeout=a.delai, cookies=cookies)
        while time.monotonic() < fin:
            for routes in ROUTES_ONGLETS.values():
                for p in routes:
                    t = time.perf_counter()
                    try:
                        rr = c.get(p)
                        if rr.status_code >= 500:
                            erreurs.append(f"{p} {rr.status_code}")
                    except httpx.HTTPError as e:
                        erreurs.append(f"{p} {type(e).__name__}")
                    lat.setdefault(p, []).append(time.perf_counter() - t)

    th = [threading.Thread(target=utilisateur) for _ in range(a.clients)]
    for x in th:
        x.start()
    for x in th:
        x.join()
    for p, v in lat.items():
        v.sort()
        res["charge"][p] = {"n": len(v), "median_ms": round(v[len(v) // 2] * 1000),
                            "p95_ms": round(v[int(len(v) * 0.95)] * 1000), "max_ms": round(v[-1] * 1000)}
    res["erreurs"] = erreurs[:20]
    res["n_erreurs"] = len(erreurs)
    return res


def main() -> None:
    ap = argparse.ArgumentParser()
    sp = ap.add_subparsers(dest="cmd", required=True)
    m = sp.add_parser("moteur")
    m.add_argument("--dossier", required=True)
    m.add_argument("--marches", type=int, default=120)
    m.add_argument("--latence-ms", type=float, default=120)
    m.add_argument("--jours", type=int, default=30)
    p = sp.add_parser("api")
    p.add_argument("--dossier", required=True)
    p.add_argument("--port", type=int, default=8811)
    q = sp.add_parser("mesurer")
    q.add_argument("--port", type=int, default=8811)
    q.add_argument("--duree", type=float, default=60)
    q.add_argument("--clients", type=int, default=4)
    q.add_argument("--delai", type=float, default=30, help="délai maximal d'une requête (s)")
    a = ap.parse_args()
    if a.cmd == "moteur":
        asyncio.run(moteur(a))
    elif a.cmd == "api":
        api(a)
    else:
        print(json.dumps(mesurer(a), ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
