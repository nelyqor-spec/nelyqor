#!/usr/bin/env python3
"""PATCH 18 — banc : FAUX flux en direct (aucun réseau, aucune donnée réelle) pour tester les courbes sur le banc.

Alimente l'objet `Direct` du service des graphiques EXACTEMENT comme le WebSocket de Bitvavo le ferait (messages
ticker / candle / trade au format Bitvavo, rattrapage REST simulé), pour les marchés donnés : marche aléatoire de
prix, transactions à intervalles irréguliers. Sert à mesurer l'application (temps réel, reconnexion, largeur).

  python scripts/banc_flux_direct.py --racine D/graphiques --marches C0-EUR,C5-EUR [--tx-par-s 3] [--duree-s 0]
"""
from __future__ import annotations

import argparse
import random
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.graphiques.direct import DUREES_MS, RECENTES, Direct  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--racine", required=True)
    ap.add_argument("--marches", required=True)
    ap.add_argument("--tx-par-s", type=float, default=3.0)
    ap.add_argument("--duree-s", type=float, default=0, help="0 = sans fin")
    a = ap.parse_args()
    marches = a.marches.split(",")
    d = Direct(a.racine)
    rnd = random.Random(42)
    from backend.graphiques.magasin import Magasin
    mag = Magasin(a.racine)
    prix = {}
    for i, m in enumerate(marches):          # même niveau de prix que l'historique déjà au magasin (cohérence)
        b = mag.lire(m, "15m", n=1) if mag.annees(m, "15m") else []
        prix[m] = float(b[-1][4]) if b else 100.0 * (1 + i)
    now = int(time.time() * 1000)
    for m in marches:   # rattrapage « REST » : 24 h de bougies 1 min / 5 min et 200 transactions sur 10 min
        d.suivre_transactions(m)
        p, bg = prix[m], {}
        for iv, n in RECENTES.items():
            pas = DUREES_MS[iv]
            t0 = now // pas * pas - n * pas
            serie = []
            for k in range(n):
                o = p
                p *= 1 + rnd.gauss(0, 0.002 if iv == "1m" else 0.004)
                serie.append([t0 + k * pas, str(o), str(max(o, p) * 1.001), str(min(o, p) * 0.999), str(p), "1"])
            bg[iv] = serie
        tx = [{"id": f"r{m}{k}", "timestamp": now - 600_000 + k * 3000, "price": str(p * (1 + rnd.gauss(0, 0.0005))),
               "amount": "0.1"} for k in range(200)]
        d.rattraper(m, list(reversed(tx)), bg)
        prix[m] = float(tx[-1]["price"])
    d.ecrire()
    fin = time.monotonic() + a.duree_s if a.duree_s else None
    n = 0
    while fin is None or time.monotonic() < fin:
        time.sleep(rnd.expovariate(a.tx_par_s))
        m = rnd.choice(marches)
        prix[m] *= 1 + rnd.gauss(0, 0.0008)
        t = int(time.time() * 1000)
        n += 1
        d.recevoir({"event": "trade", "market": m, "id": f"w{n}", "timestamp": t, "price": f"{prix[m]:.6f}",
                    "amount": "0.05", "side": "buy"})
        d.recevoir({"event": "ticker", "market": m, "lastPrice": f"{prix[m]:.6f}",
                    "bestBid": f"{prix[m] * 0.9995:.6f}", "bestAsk": f"{prix[m] * 1.0005:.6f}"})
        for iv, pas in DUREES_MS.items():
            ts = t // pas * pas
            d.recevoir({"event": "candle", "market": m, "interval": iv,
                        "candle": [[ts, f"{prix[m]:.6f}", f"{prix[m] * 1.001:.6f}", f"{prix[m] * 0.999:.6f}",
                                    f"{prix[m]:.6f}", "1"]]})
        d.ecrire()


if __name__ == "__main__":
    main()
