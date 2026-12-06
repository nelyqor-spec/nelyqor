#!/usr/bin/env python3
"""Version 2026.12 — vérifie le TEMPS RÉEL des graphiques contre le vrai WebSocket PUBLIC de Bitvavo (CI).

Lance le flux du service « graphiques » pendant N secondes (ticker de tous les marchés EUR, bougies en formation des
marchés liquides et d'un marché « consulté »), puis contrôle : nombre de marchés reçus, fraîcheur des prix, bougies
en formation alignées et cohérentes, fréquence des écritures. Code de sortie 1 si le temps réel n'est pas démontré.

  python scripts/verifier_graphiques_direct.py --duree-s 120 --dossier /tmp/g
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path

os.environ.setdefault("NELYQOR_ROLE", "lab")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.graphiques.direct import DUREES_MS, executer, lire, message_client  # noqa: E402
from backend.market_data.bitvavo_rest import BitvavoREST  # noqa: E402


async def principal(a: argparse.Namespace) -> int:
    racine, dem = Path(a.dossier), Path(a.dossier) / "_demandes"
    dem.mkdir(parents=True, exist_ok=True)
    (dem / a.consulte).touch()                                   # un graphique « ouvert » dans l'application
    rest = BitvavoREST()
    arret = asyncio.Event()
    tache = asyncio.create_task(executer("wss://ws.bitvavo.com/v2/", rest, racine, dem, arret))
    echantillons: list[tuple[float, float | None]] = []
    t_fin = time.monotonic() + a.duree_s
    while time.monotonic() < t_fin:
        await asyncio.sleep(5)
        d = lire(racine, "BTC-EUR")
        echantillons.append((time.time(), d.get("ecrit_ms") if d else None))
    arret.set()
    tache.cancel()
    await asyncio.gather(tache, return_exceptions=True)
    await rest.aclose()
    now = int(time.time() * 1000)
    fichiers = sorted(racine.glob("*-EUR/direct.json"))
    avec_prix = avec_bougies = 0
    ages = []
    incoherentes = 0
    for f in fichiers:
        d = json.loads(f.read_text())
        if d.get("prix_ms"):
            avec_prix += 1
            ages.append(now - int(d["prix_ms"]))
        for iv, bs in (d.get("bougies") or {}).items():
            if bs:
                avec_bougies += 1
            for b in bs:
                if int(b[0]) % DUREES_MS[iv] or b[2] < max(b[1], b[4]) or b[3] > min(b[1], b[4]):
                    incoherentes += 1
    btc = message_client(lire(racine, "BTC-EUR"), "1m", now)
    cons = message_client(lire(racine, a.consulte), "1m", now)
    maj = [e for _, e in echantillons if e]
    rythme = len(set(maj))
    res = {"marches_avec_prix": avec_prix, "series_de_bougies": avec_bougies, "bougies_incoherentes": incoherentes,
           "age_prix_median_ms": sorted(ages)[len(ages) // 2] if ages else None,
           "btc": {k: btc.get(k) for k in ("disponible", "prix", "age_prix_ms", "age_bougies_ms")},
           "btc_bougie_1m_en_formation": (btc.get("bougies") or [None])[-1],
           "consulte": {"marche": a.consulte, "disponible": cons.get("disponible"),
                        "bougies_1m": len(cons.get("bougies") or [])},
           "ecritures_btc_distinctes": rythme, "echantillons": len(echantillons)}
    print(json.dumps(res, ensure_ascii=False, indent=1))
    ok = (avec_prix >= 50 and incoherentes == 0 and btc.get("disponible") and (btc.get("age_prix_ms") or 1e9) < 15_000
          and cons.get("disponible") and len(cons.get("bougies") or []) >= 1 and rythme >= len(echantillons) // 2)
    print("TEMPS_REEL", "DEMONTRE" if ok else "NON DEMONTRE")
    return 0 if ok else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--duree-s", type=float, default=120)
    ap.add_argument("--dossier", default="graphiques_direct")
    ap.add_argument("--consulte", default="LINK-EUR")
    return asyncio.run(principal(ap.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
