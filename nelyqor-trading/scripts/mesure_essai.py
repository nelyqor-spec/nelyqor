#!/usr/bin/env python3
"""PATCH 16 — mesure du moteur d'essai (durée de cycle, délai de décision, mémoire, CPU) sur une source SYNTHÉTIQUE
locale (faux Bitvavo public des tests) : 13 marchés, 14 portefeuilles (7 méthodes × 100 € / 500 €).

  python scripts/mesure_essai.py --cycles 120 --marches 13
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("NELYQOR_ROLE", "lab")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.essai.direct import UNIVERS, ServiceEssai  # noqa: E402
from backend.essai.verification import verifier_dossier  # noqa: E402
from tests.test_patch16_essai_direct import MIN, FauxBitvavo, Horloge  # noqa: E402


async def mesurer(cycles: int, n: int) -> dict:
    with tempfile.TemporaryDirectory() as d:
        h = Horloge()
        rest = FauxBitvavo(h, tuple(UNIVERS[:n]))
        svc = ServiceEssai(Path(d), rest, horloge=h, univers=tuple(UNIVERS[:n]))
        await svc.demarrer()
        for _ in range(cycles):
            h.t += MIN
            await svc.cycle()
        etat = json.loads((Path(d) / "etat.json").read_text())
        pb, _ = verifier_dossier(Path(d))
        svc.fermer()
        return {"marches": n, "bras": len(etat["bras"]), "cycles": cycles, **etat["mesures"],
                "achats": sum(b["achats"] for b in etat["bras"]), "ventes": sum(b["ventes"] for b in etat["bras"]),
                "anomalies": pb}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cycles", type=int, default=120)
    ap.add_argument("--marches", type=int, default=13)
    a = ap.parse_args()
    r = asyncio.run(mesurer(a.cycles, a.marches))
    print(json.dumps(r, indent=1, ensure_ascii=False))
    return 1 if r["anomalies"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
