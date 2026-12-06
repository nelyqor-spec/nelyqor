#!/usr/bin/env python3
"""PATCH 17 (P0) — mesure du service des graphiques (aucun réseau : faux Bitvavo public avec latence) :

1. délai entre l'ouverture du graphique d'un marché JAMAIS téléchargé (demande prioritaire déposée par l'API) et le
   moment où l'API peut l'afficher, alors que le service est en plein cycle de téléchargement ;
2. débit de requêtes vers Bitvavo (poids par minute) : la limite de 1000 par minute est PAR ADRESSE IP, donc partagée
   avec le moteur principal, le moteur d'essai et le laboratoire.

  python scripts/mesure_graphiques.py [--marches 300] [--latence-ms 80] [--attente-demande-s 20] [--duree-s 120]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.graphiques import service  # noqa: E402
from backend.graphiques.lecture import demander, servir  # noqa: E402
from backend.graphiques.magasin import UNITES_MS, Magasin  # noqa: E402

DEBUT_COTATION = 1_546_300_800_000   # 1er janvier 2019


class FauxPublic:
    def __init__(self, n: int, latence_s: float) -> None:
        self.n, self.latence_s = n, latence_s
        self.appels: list[float] = []

    async def markets(self) -> list[dict]:
        return [{"market": f"C{i:03d}-EUR", "quote": "EUR", "status": "trading"} for i in range(self.n)]

    async def candles(self, market: str, interval: str, limit: int = 1440, start: int | None = None,
                      end: int | None = None) -> list[list]:
        await asyncio.sleep(self.latence_s)
        self.appels.append(time.monotonic())
        pas = UNITES_MS[interval]
        now = int(time.time() * 1000)
        fin = min(end if end is not None else now, now)
        deb = max(start if start is not None else fin - limit * pas, DEBUT_COTATION)
        t0 = -(-deb // pas) * pas
        ts = list(range(t0, fin, pas))[-limit:]
        return [[t, "1.0", "1.1", "0.9", "1.05", "3"] for t in reversed(ts)]   # Bitvavo : du plus récent au plus ancien


async def run(a: argparse.Namespace) -> dict:
    d = Path(tempfile.mkdtemp())
    mag, dem = Magasin(d / "g"), d / "demandes"
    dem.mkdir()
    rest = FauxPublic(a.marches, a.latence_ms / 1000)
    cible = f"C{a.marches - 1:03d}-EUR"        # dernier marché de la liste : jamais atteint vite sans priorité
    res: dict = {"marches": a.marches, "latence_ms": a.latence_ms}
    t0 = time.monotonic()

    async def service_en_boucle() -> None:
        # même boucle que la production (backend/graphiques/service.py), intervalle réduit
        while True:
            await service.cycle(rest, mag, dem, None, budget_s=a.duree_s * 3)
            for _ in range(5):
                await asyncio.sleep(1)
                if service.demandes(dem, mag):
                    break

    tache = asyncio.create_task(service_en_boucle())
    await asyncio.sleep(a.attente_demande_s)        # le service est en plein cycle
    demander(dem, cible)
    td = time.monotonic()
    dispo = None
    while time.monotonic() - td < a.duree_s:
        r = servir(mag, dem, cible, "4h")
        if r["disponible"]:
            dispo = time.monotonic() - td
            break
        await asyncio.sleep(0.25)
    tache.cancel()
    fen = [x for x in rest.appels if x >= t0]
    duree = (fen[-1] - fen[0]) if len(fen) > 1 else 1.0
    res.update({"demande_servie_apres_s": None if dispo is None else round(dispo, 1),
                "attente_maximale_s": a.duree_s,
                "requetes": len(fen), "poids_par_minute": round(len(fen) / duree * 60),
                "part_de_la_limite_ip_1000_par_min": f"{len(fen) / duree * 60 / 10:.0f} %"})
    return res


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--marches", type=int, default=300)
    ap.add_argument("--latence-ms", type=float, default=80)
    ap.add_argument("--attente-demande-s", type=float, default=20)
    ap.add_argument("--duree-s", type=float, default=120)
    print(json.dumps(asyncio.run(run(ap.parse_args())), ensure_ascii=False))


if __name__ == "__main__":
    main()
