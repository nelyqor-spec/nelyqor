#!/usr/bin/env python3
"""PATCH 17 — mesure du moteur principal à l'échelle réelle (N marchés EUR synthétiques, aucun réseau) :
durée d'un cycle rapide (5 s) et d'un cycle de décision (60 s), BLOCAGE MAXIMAL de la boucle asyncio (pendant lequel
ni le flux WebSocket, ni la surveillance à la seconde, ni la vigie ne peuvent tourner), et fonctions les plus coûteuses.

  python scripts/mesure_moteur.py --marches 250 --cycles 3 [--profil]
"""
from __future__ import annotations

import argparse
import asyncio
import cProfile
import io
import json
import os
import pstats
import resource
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("NELYQOR_ROLE", "lab")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from bench import Pub  # noqa: E402

from backend.core.clock import FakeClock  # noqa: E402
from backend.core.config import Settings  # noqa: E402
from backend.runner import Engine  # noqa: E402
from backend.storage.db import Database  # noqa: E402


async def surveiller_boucle(stop: asyncio.Event, out: list[float], pas: float = 0.02) -> None:
    """Retard de réveil d'une tâche qui veut tourner toutes les 20 ms = temps pendant lequel la boucle est bloquée."""
    while not stop.is_set():
        t = time.perf_counter()
        await asyncio.sleep(pas)
        out.append(time.perf_counter() - t - pas)


class PubLent(Pub):
    """Même univers, avec une latence réseau par requête REST (le serveur réel attend Bitvavo : la boucle tourne)."""

    def __init__(self, clock: FakeClock, n: int, latence_s: float) -> None:
        super().__init__(clock, n)
        self.latence_s = latence_s
        self.requetes: dict[str, int] = {}
        self.octets: dict[str, int] = {}

    async def ticker_book(self):  # noqa: ANN201
        await asyncio.sleep(self.latence_s)
        self.n_lectures = getattr(self, "n_lectures", 0) + 1  # carnets qui bougent (sinon « flux figé » artificiel)
        return [{**b, "bidSize": str(100 + self.n_lectures % 7)} for b in await super().ticker_book()]

    async def candles(self, market, interval, limit=500, **k):  # noqa: ANN001,ANN201
        await asyncio.sleep(self.latence_s)
        if interval == "5m":
            # PATCH 23 (refonte) : bougies 5 min synthétiques, découpées dans les bougies horaires (12 par heure)
            rows = []
            for ts, r in self.df[market].tail(limit // 12 + 2).iterrows():
                o, c = float(r.open), float(r.close)
                for i in range(12):
                    a_, b_ = o + (c - o) * i / 12, o + (c - o) * (i + 1) / 12
                    rows.append([int(ts) + i * 300_000, a_, max(a_, b_), min(a_, b_), b_, float(r.volume) / 12])
            rows = [x for x in rows if x[0] <= self.clock.now_ms()][-limit:]
        else:
            rows = await super().candles(market, interval, limit=limit, **k)
        self.requetes[interval] = self.requetes.get(interval, 0) + 1
        self.octets[interval] = self.octets.get(interval, 0) + len(json.dumps(rows, default=str))
        return rows


class Horloge(FakeClock):
    """Horloge simulée qui avance AUSSI avec le temps réel écoulé (un long cycle vieillit vraiment les données)."""

    def __init__(self, ms: int) -> None:
        super().__init__(ms)
        self._t0 = time.monotonic()

    def now_ms(self) -> int:
        return super().now_ms() + int((time.monotonic() - self._t0) * 1000)


def _cpu(ru: resource.struct_rusage) -> float:
    return ru.ru_utime + ru.ru_stime


async def run(a: argparse.Namespace) -> dict:
    tmp = Path(tempfile.mkdtemp())
    clock = Horloge(int(time.time() * 1000) // 3_600_000 * 3_600_000)
    s = Settings(db_path=tmp / "b.db", role="engine", secrets_dir=tmp, cadence_decision=a.cadence)
    pub = PubLent(clock, a.marches, a.latence_ms / 1000)
    eng = Engine(s, Database(s.db_path), pub, clock)
    if a.experimental:      # PATCH 25 : coût du mode expérimental (mutualisation par lots de 5 marchés)
        from backend.portfolio.experimental import CLE_REGLAGE
        eng.db.kv_set(CLE_REGLAGE, {"actif": True, "par": "mesure"}, clock.now_ms())
    ru0 = resource.getrusage(resource.RUSAGE_SELF)
    eng.start()
    stop, retards, perimes = asyncio.Event(), [], []
    mon = asyncio.create_task(surveiller_boucle(stop, retards))

    async def vigie() -> None:  # la vraie vigie du moteur (toutes les 5 s en production ; 1 s ici)
        while not stop.is_set():
            await asyncio.sleep(1)
            eng._last_hb_ms = 0  # force l'écriture du battement par la vigie
            eng.vigil_once()
            hb = eng.db.kv_get("engine_heartbeat", {}) or {}
            perimes.append(not hb.get("data_ok", True))
    vg = asyncio.create_task(vigie())
    prof = cProfile.Profile() if a.profil else None
    rapides, decisions = [], []
    for i in range(a.cycles):
        for k in range(12):                         # 12 cycles de 5 s = une minute ; le 1er est un cycle de décision
            t = time.perf_counter()
            if prof and k == 0 and i == a.cycles - 1:
                prof.enable()
            await eng.step()
            if prof and k == 0 and i == a.cycles - 1:
                prof.disable()
            (decisions if k == 0 else rapides).append(time.perf_counter() - t)
            await asyncio.sleep(0)
            clock.advance(5_000)
    stop.set()
    await mon
    await vg
    r = sorted(retards)
    res = {"marches": a.marches, "cycles_decision": len(decisions), "experimental": a.experimental,
           "mutualisation": eng.mutualisation.resume() if a.experimental else None,
           "decision_s": [round(x, 2) for x in decisions], "rapide_s_median": round(sorted(rapides)[len(rapides) // 2], 3),
           "rapide_s_max": round(max(rapides), 3), "blocage_boucle_max_s": round(r[-1], 2),
           "blocage_boucle_p99_s": round(r[int(len(r) * 0.99)], 3),
           "latence_reseau_ms": a.latence_ms,
           "vigie_donnees_perimees": f"{sum(perimes)}/{len(perimes)}",
           "rss_mo": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1),
           # PATCH 23 (refonte) : cadence, temps CPU consommé, requêtes de bougies et volume JSON reçu, par intervalle
           "cadence": a.cadence, "cpu_s": round(_cpu(resource.getrusage(resource.RUSAGE_SELF)) - _cpu(ru0), 1),
           "requetes_bougies": dict(pub.requetes), "octets_bougies": dict(pub.octets),
           "marches_series_glissantes": sum(1 for r in (eng.db.kv_get("scanner") or {}).get("rows", [])
                                            if r.get("serie_decision") == "glissante")}
    if prof:
        b = io.StringIO()
        pstats.Stats(prof, stream=b).sort_stats("cumulative").print_stats(35)
        res["profil"] = b.getvalue()
    return res


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--marches", type=int, default=250)
    ap.add_argument("--cycles", type=int, default=3)
    ap.add_argument("--profil", action="store_true")
    ap.add_argument("--experimental", action="store_true", help="PATCH 25 : mode expérimental actif")
    ap.add_argument("--latence-ms", type=float, default=0.0, help="latence simulée de chaque requête REST")
    ap.add_argument("--cadence", choices=["glissante", "horaire"], default="glissante")
    r = asyncio.run(run(ap.parse_args()))
    p = r.pop("profil", None)
    print(json.dumps(r, ensure_ascii=False))
    if p:
        print(p)


if __name__ == "__main__":
    main()
