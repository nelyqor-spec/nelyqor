"""PATCH 23 — exécute les 10 scénarios obligatoires, ancien moteur contre nouveau, et écrit
reports/patch23/scenarios.json + scenarios.md.

Données SYNTHÉTIQUES : mécanique du moteur seulement (réactivité, doublons, coupures, latences, CPU, mémoire).
Aucun chiffre de résultat produit ici n'est une preuve de rentabilité.

Usage : TZ=UTC NELYQOR_ROLE=lab python scripts/scenarios_patch23.py [--paralleles 4] [scenario ...]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tempfile
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

RACINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RACINE))


def _un(args: tuple[str, str]) -> dict:
    from tests.scenarios_moteur import executer
    nom, version = args
    with tempfile.TemporaryDirectory() as d:
        return asyncio.run(executer(Path(d), nom, version))


def _md(rows: list[dict]) -> str:
    def f(x: object) -> str:
        return "—" if x is None else (f"{x:.2f}" if isinstance(x, float) else str(x))
    out = ["# PATCH 23 — scénarios du moteur complet (données SYNTHÉTIQUES)", "",
           "Mécanique seulement : aucun résultat ci-dessous n'est une preuve de rentabilité.", "",
           "| Scénario | Moteur | Achats | Ventes | Doublons | Renforts | Opport. manquées | Délai détection (s) | "
           "Net (€) | Perte max (€) | Faux signaux | Ventes prématurées | Latence p50/p95/p99 (ms) | CPU (s) | RSS (Mo) | "
           "Erreurs |", "|" + "---|" * 16]
    for r in rows:
        la = r["latence_interne_ms"]
        out.append(f"| {r['scenario']} | {r['version']} | {r['achats']} | {r['ventes']} | {r['doublons']} | "
                   f"{r['renforts']} | {r['opportunites_manquees']}/{r['opportunites']} | "
                   f"{', '.join(f'{x:.0f}' for x in r['delai_detection_s']) or '—'} | {r['resultat_net_eur']:+.3f} | "
                   f"{r['perte_max_eur']:.3f} | {r['faux_signaux']} | {r['ventes_prematurees']} | "
                   f"{f(la['p50'])} / {f(la['p95'])} / {f(la['p99'])} | {r['cpu_s']} | {r['rss_mo']} | "
                   f"{r['erreurs_boucle']} |")
    return "\n".join(out) + "\n"


def main() -> None:
    from tests.scenarios_moteur import SCENARIOS
    ap = argparse.ArgumentParser()
    ap.add_argument("scenarios", nargs="*")
    ap.add_argument("--paralleles", type=int, default=4)
    ap.add_argument("--sortie", default=str(RACINE / "reports" / "patch23"))
    a = ap.parse_args()
    noms = a.scenarios or list(SCENARIOS)
    travaux = [(n, v) for n in noms for v in ("ancien", "nouveau")]
    with ProcessPoolExecutor(max_workers=a.paralleles, max_tasks_per_child=1) as pool:
        rows = list(pool.map(_un, travaux))
    sortie = Path(a.sortie)
    sortie.mkdir(parents=True, exist_ok=True)
    (sortie / "scenarios.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1))
    (sortie / "scenarios.md").write_text(_md(rows))
    print(_md(rows))


if __name__ == "__main__":
    main()
