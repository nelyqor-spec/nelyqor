#!/usr/bin/env python3
"""PATCH 30 — diagnostic du graphique 24 h « en ligne droite » (cas PORTAL-EUR) sur l'API PUBLIQUE de Bitvavo.

Rejoue le VRAI chemin des courbes (``graphiques.direct.Direct`` puis ``graphiques.courbe.construire``) dans un dossier
jetable, dans trois situations : (1) rattrapage REST réussi, (2) rattrapage absent (marché pas encore consulté ou
rattrapage en échec : seules les bougies du flux en direct existent), (3) même situation avec le repli PATCH 30 sur les
bougies 15 min du magasin. Compte les points tracés et les bougies 5 min plates. Aucune clé, aucun ordre.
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

from backend.graphiques import courbe  # noqa: E402
from backend.graphiques.direct import RECENTES, Direct  # noqa: E402
from backend.graphiques.magasin import Magasin  # noqa: E402
from backend.market_data.bitvavo_rest import BitvavoREST  # noqa: E402

MARCHES = ["PORTAL-EUR", "MOODENG-EUR", "BTC-EUR"]


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    rest = BitvavoREST()
    res: dict = {"genere_ms": int(time.time() * 1000), "marches": {}}
    t24 = {t["market"]: t for t in await rest.ticker_24h()}
    for m in MARCHES:
        r: dict = {"ticker_24h": {k: t24.get(m, {}).get(k) for k in ("open", "last", "high", "low", "volumeQuote")}}
        b5 = await rest.candles(m, "5m", limit=RECENTES["5m"])
        b1 = await rest.candles(m, "1m", limit=RECENTES["1m"])
        b15 = await rest.candles(m, "15m", limit=200)
        plates = sum(1 for b in b5 if float(b[1]) == float(b[2]) == float(b[3]) == float(b[4]))
        r["bougies_5m_recues"] = len(b5)
        r["bougies_5m_plates"] = plates
        r["bougies_1m_recues"] = len(b1)
        ts5 = sorted(int(b[0]) for b in b5)
        r["trous_5m"] = sum(1 for x, y in zip(ts5, ts5[1:]) if y - x > 300_000)
        now = int(time.time() * 1000)
        for cas in ("rattrapage", "sans_rattrapage", "sans_rattrapage_repli_15m"):
            with tempfile.TemporaryDirectory() as tmp:
                d = Direct(tmp, horloge=lambda: now)
                if cas == "rattrapage":
                    d.suivre_transactions(m)
                    d.rattraper(m, [], {"1m": b1, "5m": b5})
                # flux en direct : quelques bougies seulement (GARDER), comme après un abonnement récent
                for b in sorted(b5, key=lambda x: int(x[0]))[-5:]:
                    d.recevoir({"event": "candle", "market": m, "interval": "5m", "candle": [b]})
                d.recevoir({"event": "ticker", "market": m, "lastPrice": t24.get(m, {}).get("last") or b5[0][4]})
                d.ecrire()
                if cas.endswith("repli_15m"):
                    Magasin(tmp).ajouter(m, "15m", b15, now)
                c = courbe.construire(tmp, m, "24h", now)
                r[cas] = {"points": len(c.get("points") or []), "disponible": c.get("disponible"),
                          "couverture_complete": c.get("couverture_complete"),
                          "resolution_libelle": c.get("resolution_libelle"), "repli": c.get("repli"),
                          "min": min((p[1] for p in c.get("points") or [[0, 0]])),
                          "max": max((p[1] for p in c.get("points") or [[0, 0]]))}
        res["marches"][m] = r
    await rest.aclose()
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(res, ensure_ascii=False, indent=1))
    print(json.dumps(res, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
