"""Correction complémentaire du PATCH 14 — étude des TROIS méthodes d'entrée anticipée sur les nouvelles cotations de
Bitvavo, à partir des TRANSACTIONS PUBLIQUES RÉELLES (prix, quantité, côté de l'agresseur) agrégées à la seconde.
Aucune clé, aucun ordre, aucune base de production.

Données : pour chaque cotation apparue dans les `--jours` derniers jours, les transactions heure par heure depuis la
première bougie, dans la limite de `--requetes` appels par marché (couverture CONTIGUË depuis l'ouverture ; heures non
couvertes exclues, jamais extrapolées). Carnet d'ordres historique : NON publié par Bitvavo -> le déséquilibre du carnet
n'est évaluable qu'en observation prospective (moteur).

Protocole (fixé avant les résultats) : règles de `backend/strategies/anticipation.py` sans aucun ajustement ; sélection
sur les 60 % des cotations les plus anciennes, vérification sur les 40 % les plus récentes (inédites). Validation :
>= 30 opérations, borne basse de l'IC95 du rendement net moyen > 0 sur les DEUX parties et facteur de profit >= 1,2 sur
les inédites. Sinon : la méthode reste en observation prospective.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from etude_evenementielle import stats  # noqa: E402

from backend.strategies.anticipation import METHODES, ajouter, caracteristiques, grille, signaux, simuler  # noqa: E402

HEURE = 3_600_000


async def transactions_heure(rest: Any, m: str, h: int, budget: list[int]) -> list[dict[str, Any]] | None:
    """Transactions de l'heure [h, h+1h) ; None si le budget d'appels est épuisé avant de couvrir l'heure."""
    from backend.market_data.bitvavo_rest import BitvavoError
    vus: dict[str, dict[str, Any]] = {}
    fin = h + HEURE
    while True:
        if budget[0] <= 0:
            return None
        budget[0] -= 1
        try:
            rows = await rest.public_trades(m, limit=1000, start=h, end=fin)
        except BitvavoError:
            return None
        for r in rows:
            vus[str(r["id"])] = r
        if len(rows) < 1000:
            return list(vus.values())
        plus_ancien = min(int(r["timestamp"]) for r in rows)
        fin = plus_ancien if plus_ancien < fin else fin - 1


async def etudier(jours_max: int, heures: int, requetes: int) -> tuple[list[dict[str, Any]], list[tuple[int, str, int]]]:
    from backend.market_data.bitvavo_rest import BitvavoError, BitvavoREST
    rest = BitvavoREST()
    ops: list[dict[str, Any]] = []
    couverts: list[tuple[int, str, int]] = []
    try:
        now = int(time.time() * 1000)
        for m in [x["market"] for x in await rest.markets() if str(x["market"]).endswith("-EUR")]:
            try:
                jours = await rest.candles(m, "1d", limit=1000)
            except BitvavoError:
                continue
            if not jours:
                continue
            debut = min(int(r[0]) for r in jours)
            if now - debut > jours_max * 86_400_000 or now - debut < 4 * 86_400_000:
                continue
            budget, secs, h = [requetes], [], debut
            while h < debut + heures * HEURE:
                tr = await transactions_heure(rest, m, h, budget)
                if tr is None:
                    break                                  # couverture contiguë : on s'arrête à la première heure incomplète
                for r in sorted(tr, key=lambda x: (int(x["timestamp"]), str(x["id"]))):
                    ajouter(secs, int(r["timestamp"]), float(r["price"]), float(r["amount"]), r.get("side"))
                h += HEURE
            if not secs or h == debut:
                continue
            d0 = int(secs[0][0])
            g = grille(secs, d0, (h // 1000) - 1)
            f = caracteristiques(g)
            sg = signaux(g, f)
            for meth in METHODES:
                for o in simuler(g, f, sg[meth], meth, m, d0):
                    ops.append({**o, "methode": meth, "cotation": debut})
            couverts.append((debut, m, (h - debut) // HEURE))
            print(f"{m}: {(h - debut) // HEURE} h couvertes, {len(secs)} secondes actives", flush=True)
    finally:
        await rest.client.aclose()
    return ops, couverts


def resume(ops: list[dict[str, Any]], heures: float) -> dict[str, Any]:
    st = stats([o["net"] for o in ops])
    if not ops:
        return st
    n = len(ops)
    cum = pic = dd = cap = 0.0
    for o in sorted(ops, key=lambda x: x["t"]):
        r = o["fraction"] * o["net"]                  # rendement sur capital avec la taille selon le risque
        cap += r
        cum += o["net"]
        pic = max(pic, cum)
        dd = min(dd, cum - pic)
    moy = lambda k: round(sum(float(o[k]) for o in ops) / n, 5)  # noqa: E731
    return {**st, "opportunites_par_jour_et_cotation": round(n / max(heures / 24, 1e-9), 3),
            "duree_moyenne_s": moy("duree_s"), "avance_dans_le_mouvement": moy("avance"), "achats_au_sommet": moy("au_sommet"),
            "potentiel_max_60min": moy("mfe"), "faux_signaux": moy("faux"), "retournements_brutaux": moy("brutal"),
            "sorties_prematurees": moy("prematuree"), "brut_moyen": moy("brut"),
            "cout_moyen": round(sum(o["brut"] - o["net"] for o in ops) / n, 5), "distance_stop_moyenne": moy("stop_dist"),
            "perte_max_cumulee": round(dd, 4), "rendement_capital_taille_risque": round(cap, 5)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--jours", type=int, default=540)
    ap.add_argument("--heures", type=int, default=72)
    ap.add_argument("--requetes", type=int, default=50)
    ap.add_argument("--out", default="reports/etude_anticipation.json")
    a = ap.parse_args()
    ops, couverts = asyncio.run(etudier(a.jours, a.heures, a.requetes))
    couverts.sort()
    coupe = int(len(couverts) * 0.6)
    groupes = {"etude": {m for _, m, _ in couverts[:coupe]}, "inedites": {m for _, m, _ in couverts[coupe:]}}
    hres = {g: sum(h for _, m, h in couverts if m in ms) for g, ms in groupes.items()}
    res = {meth: {g: resume([o for o in ops if o["methode"] == meth and o["marche"] in ms], hres[g])
                  for g, ms in groupes.items()} for meth in METHODES}
    cand = [(v["etude"]["ic95"][0], k) for k, v in res.items() if v["etude"].get("operations", 0) >= 30]
    choix = max(cand)[1] if cand else None
    vi = res[choix]["inedites"] if choix else {}
    valide = bool(choix) and vi.get("operations", 0) >= 30 and vi["ic95"][0] > 0 and vi["facteur_profit"] >= 1.2 \
        and res[choix]["etude"]["ic95"][0] > 0
    rapport = {"cotations": len(couverts), "heures_couvertes": hres, "resultats": res, "choix_sur_etude": choix,
               "valide_sur_inedites": valide, "couverture": couverts,
               "limites": "transactions publiques à la seconde ; carnet historique indisponible ; couverture limitée "
                          "par le budget d'appels (heures contiguës depuis l'ouverture)"}
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(rapport, indent=1, default=str))
    print("cotations", len(couverts), "heures", hres)
    for k, v in res.items():
        for g in ("etude", "inedites"):
            x = v[g]
            ic = x.get("ic95") or [0, 0]
            print(f"{k:14} {g:8} n={x.get('operations', 0):5} moy={x.get('moyenne_nette', 0):+.4f} "
                  f"ic=[{ic[0]:+.4f},{ic[1]:+.4f}] PF={x.get('facteur_profit', 0):.2f} gagn={x.get('gagnantes', 0)} "
                  f"brut={x.get('brut_moyen', 0):+.4f} cout={x.get('cout_moyen', 0):.4f} avance={x.get('avance_dans_le_mouvement', 0)} "
                  f"sommet={x.get('achats_au_sommet', 0)} mfe={x.get('potentiel_max_60min', 0)} faux={x.get('faux_signaux', 0)} "
                  f"brutal={x.get('retournements_brutaux', 0)} prem={x.get('sorties_prematurees', 0)} "
                  f"duree={x.get('duree_moyenne_s', 0)} stop={x.get('distance_stop_moyenne', 0)} dd={x.get('perte_max_cumulee', 0)} "
                  f"cap={x.get('rendement_capital_taille_risque', 0)} freq={x.get('opportunites_par_jour_et_cotation', 0)}")
    print("CHOIX (étude) :", choix, "— VALIDÉ sur inédites" if valide else "— NON VALIDÉ sur inédites")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
