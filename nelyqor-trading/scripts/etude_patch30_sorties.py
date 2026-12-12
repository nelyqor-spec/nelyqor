#!/usr/bin/env python3
"""PATCH 30 — étude des politiques de sortie sur bougies 1 min RÉELLES de Bitvavo (API publique, aucune clé).

  python scripts/download_candles.py --interval 1m --days 60 --markets "$MARCHES" --root ../m1
  python scripts/etude_patch30_sorties.py --root ../m1 --markets "$MARCHES" --out reports/patch30/etude_sorties.json

Protocole pré-enregistré (aucun paramètre choisi sur les données de validation) :
1. mêmes entrées pour toutes les politiques : « accélération » (règle fixe, causale) et entrées aléatoires (graine fixe) ;
   chaque entrée est simulée seule : TOUTES les politiques sont jugées sur exactement les mêmes opérations ;
2. calibration = 60 % premiers du temps, validation = 40 % derniers ; la politique retenue est celle du meilleur
   rendement net moyen en CALIBRATION (coûts normaux, entrées « accélération »), puis évaluée UNE fois en validation ;
3. coûts normaux et dégradés ; mises de 20 € (capital fictif 100 €, 5 positions) et 100 € (capital fictif 500 €) ;
4. réentrée : attente 0, 30 et 120 min après une sortie, au plus 3 entrées par 24 h et par marché.
Une politique n'est pas retenue sur une transaction particulière : seules les moyennes et leur t sont lus.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.data.store import CandleStore  # noqa: E402
from backend.research.sorties_patch30 import (COUTS_DEGRADES, COUTS_NORMAUX, Politique, entrees_acceleration,  # noqa: E402
                                              entrees_aleatoires, politiques_grille, simuler, synthese)


def charger(root: str, marches: list[str]) -> dict[str, object]:
    st = CandleStore(root)
    out = {}
    for m in marches:
        try:
            df = st.load_real(m, "1m")
        except Exception as e:  # noqa: BLE001
            print(f"{m}: lecture impossible ({type(e).__name__})", file=sys.stderr)
            continue
        if len(df) > 5000:
            out[m] = df[["open", "high", "low", "close", "volume"]]
    return out


def evaluer(donnees: dict, entrees: dict, pol: Politique, couts, debut: int, fin: int, attente: int | None = None) -> list:
    """``attente`` None : entrées indépendantes (même ensemble pour toutes les politiques) ; sinon portefeuille
    séquentiel (une position par marché, attente de réentrée en minutes, au plus 3 entrées par 24 h)."""
    ops = []
    for m, df in donnees.items():
        e = [t for t in entrees[m] if debut <= t < fin]
        ops += simuler(df, m, e, pol, couts, attente_reentree_min=attente or 0, independantes=attente is None)   # sortie possible après ``fin`` (données réelles)
    return ops


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", required=True)
    ap.add_argument("--markets", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--aleatoires", type=int, default=150, help="entrées aléatoires par marché")
    a = ap.parse_args()
    t0 = time.time()
    donnees = charger(a.root, [m.strip() for m in a.markets.split(",") if m.strip()])
    if not donnees:
        print("aucune donnée réelle", file=sys.stderr)
        return 2
    tmin = max(int(df.index.min()) for df in donnees.values())
    tmax = min(int(df.index.max()) for df in donnees.values())
    split = tmin + int(0.6 * (tmax - tmin))
    ent = {"acceleration": {m: entrees_acceleration(df) for m, df in donnees.items()},
           "aleatoires": {m: entrees_aleatoires(df, a.aleatoires, graine=30 + i) for i, (m, df) in enumerate(donnees.items())}}
    pols = politiques_grille()
    res: dict = {"protocole": __doc__, "marches": sorted(donnees), "periode_ms": [tmin, tmax], "separation_ms": split,
                 "bougies": {m: len(df) for m, df in donnees.items()},
                 "entrees": {k: sum(len(v) for v in d.values()) for k, d in ent.items()},
                 "calibration": {}, "validation": {}}
    for nom_e, e in ent.items():
        for couts, nom_c in ((COUTS_NORMAUX, "normaux"), (COUTS_DEGRADES, "degrades")):
            for phase, (d, f) in (("calibration", (tmin, split)), ("validation", (split, tmax))):
                for p in pols:
                    ops = evaluer(donnees, e, p, couts, d, f)
                    res[phase].setdefault(nom_e, {}).setdefault(nom_c, {})[p.nom] = {
                        "mise_20": synthese(ops, 20.0), "mise_100": synthese(ops, 100.0)}
    cal = res["calibration"]["acceleration"]["normaux"]
    candidates = {k: v["mise_20"].get("rendement_net_moyen", -1) for k, v in cal.items()
                  if not k.startswith("actuelle") and not k.startswith("objectif")}
    retenue = max(candidates, key=candidates.get)
    res["retenue"] = {"politique": retenue, "critere": "meilleur rendement net moyen en calibration (accélération, coûts normaux)"}
    pol = next(p for p in pols if p.nom == retenue)
    actuelle = pols[0]
    res["reentree"] = {}
    for attente in (0, 30, 120):
        for p in (actuelle, pol):
            ops = evaluer(donnees, ent["acceleration"], p, COUTS_NORMAUX, split, tmax, attente=attente)
            res["reentree"].setdefault(str(attente), {})[p.nom] = synthese(ops, 20.0)
    # exemples (validation, politique retenue) : opérations avec le plus grand écart au sommet, données réelles
    ops = evaluer(donnees, ent["acceleration"], pol, COUTS_NORMAUX, split, tmax)
    ops_a = evaluer(donnees, ent["acceleration"], actuelle, COUTS_NORMAUX, split, tmax)
    res["exemples_actuelle_plus_gros_abandons"] = [
        {"marche": o.marche, "t_entree": o.t_entree, "gain_max_net": round(o.gain_max_net, 4),
         "rendement_net": round(o.rendement_net, 4), "motif": o.motif}
        for o in sorted(ops_a, key=lambda x: -x.abandonne)[:10]]
    res["exemples_retenue"] = [
        {"marche": o.marche, "t_entree": o.t_entree, "gain_max_net": round(o.gain_max_net, 4),
         "rendement_net": round(o.rendement_net, 4), "motif": o.motif, "relevements": len(o.seuils)}
        for o in sorted(ops, key=lambda x: -x.gain_max_net)[:10]]
    res["duree_s"] = round(time.time() - t0, 1)
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(res, ensure_ascii=False, indent=1))
    v = res["validation"]["acceleration"]["normaux"]
    for k in (actuelle.nom, "objectif fixe +2 %", retenue):
        print(k, json.dumps(v[k]["mise_20"], ensure_ascii=False))
    # tableau complet dans le journal du workflow (l'artefact n'est pas toujours téléchargeable)
    print("R30|meta", json.dumps({k: res[k] for k in ("marches", "periode_ms", "separation_ms", "entrees", "retenue",
                                                     "duree_s")}, ensure_ascii=False))
    cles = ("operations", "rendement_net_moyen", "t", "part_gagnante", "resultat_net_eur", "frais_eur_approx",
            "drawdown_max_eur", "gain_max_moyen", "gain_abandonne_moyen", "ventes_premat_3pct_4h", "duree_moyenne_min")
    for phase in ("calibration", "validation"):
        for nom_e, parc in res[phase].items():
            for nom_c, pp in parc.items():
                for nom_p, r in pp.items():
                    m = r["mise_20"]
                    print(f"R30|{phase}|{nom_e}|{nom_c}|{nom_p}|" + "|".join(str(m.get(c)) for c in cles))
    for att, pp in res["reentree"].items():
        for nom_p, m in pp.items():
            print(f"R30|reentree|{att}|{nom_p}|" + "|".join(str(m.get(c)) for c in cles))
    for k in ("exemples_actuelle_plus_gros_abandons", "exemples_retenue"):
        print(f"R30|{k}", json.dumps(res[k], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
