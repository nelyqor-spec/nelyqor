"""PATCH 23 (détection active) — test INDÉPENDANT de la simulation Monte-Carlo de l'onglet Analyse.

Question : les pourcentages vert / rouge / bleu affichés sont-ils des probabilités CALIBRÉES, et apportent-ils une
information supérieure à une référence naïve ? Tant que la réponse n'est pas « oui » sur données réelles hors
échantillon, la simulation reste INFORMATIVE (affichée avec ses limites, jamais utilisée par le moteur).

Protocole (aucune donnée future) : bougies 15 min RÉELLES Bitvavo. À chaque origine (toutes les 12 h), la simulation
n'utilise QUE les 60 jours précédant l'origine ; l'issue réelle est ensuite lue sur les bougies suivantes (objectif ou
stop touché en premier, ou aucun, même règle d'ambiguïté que la simulation : même bougie = stop). Comparé à :
- « climatologie » : fréquences des issues RÉALISÉES des origines précédentes du même marché dont l'horizon était
  entièrement écoulé à l'origine (aucune donnée future) ;
- méthodes : blocs stationnaires (affichée), blocs même régime de volatilité, tirage indépendant.
Mesures par horizon : score de Brier à 3 classes (plus bas = meilleur), compétence = 1 − Brier / Brier climatologie
(> 0 : la simulation fait mieux que la référence), fiabilité (probabilité « vert » prévue par tranches contre fréquence
réalisée). Chronologique : 60 % premiers = choix (aucun réglage n'est fait), 40 % suivants = jugement.

  python scripts/etude_montecarlo.py --markets BTC-EUR,ETH-EUR --out etude_montecarlo.json
  python scripts/etude_montecarlo.py --synthetique
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.analyse import montecarlo as MC  # noqa: E402

PAS_ORIGINE = 48          # 12 h de bougies 15 min
FENETRE = MC.JOURS * 96
METHODES = ("blocs", "regime", "iid")
PART_CHOIX = 0.6
CLASSES = ("vert", "rouge", "bleu")
MARCHES = "BTC-EUR,ETH-EUR,SOL-EUR,XRP-EUR,ADA-EUR,DOGE-EUR,LINK-EUR,AVAX-EUR"


def issue_reelle(b: np.ndarray, i: int, obj: float, stop: float, n: int) -> str | None:
    """Issue réelle depuis la clôture de la bougie i, sur les n bougies suivantes (None si données insuffisantes)."""
    if i + n >= len(b):
        return None
    c0 = b[i, 4]
    for k in range(i + 1, i + n + 1):
        lo, h = math.log(b[k, 3] / c0), math.log(b[k, 2] / c0)
        if lo <= stop:
            return "rouge"
        if h >= obj:
            return "vert"
    return "bleu"


def brier(p: dict[str, float], issue: str) -> float:
    return sum((p[c] - (1.0 if c == issue else 0.0)) ** 2 for c in CLASSES)


def etudier_marche(b: np.ndarray, strategie: str, trajectoires: int) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    passes: dict[str, list[tuple[int, str]]] = {h: [] for h in MC.HORIZONS}
    for i in range(FENETRE, len(b) - 1, PAS_ORIGINE):
        hist = b[i - FENETRE + 1:i + 1].tolist()
        ligne: dict[str, Any] = {"i": i, "ts": int(b[i, 0])}
        for m in METHODES:
            r = MC.simuler(hist, strategie, trajectoires, m, graine=i, echantillon=1)
            if not r.get("disponible"):
                break
            ligne[m] = {h: {c: v[c] for c in CLASSES} for h, v in r["horizons"].items()}
            obj, stop = math.log(1 + r["objectif_relatif"]), math.log(1 + r["stop_relatif"])
        else:
            for h, n in MC.HORIZONS.items():
                iss = issue_reelle(b, i, obj, stop, n)
                ligne.setdefault("issue", {})[h] = iss
                connus = [x for j, x in passes[h] if j + n <= i]       # issues déjà ENTIÈREMENT écoulées
                # référence connue à l'origine ; au moins 20 issues passées, sinon l'origine n'est pas notée
                ligne.setdefault("climatologie", {})[h] = (
                    {c: sum(1 for x in connus if x == c) / len(connus) for c in CLASSES} if len(connus) >= 20 else None)
                if iss is not None:
                    passes[h].append((i, iss))
            out.append(ligne)
    return out


def resumer(lignes: list[dict[str, Any]]) -> dict[str, Any]:
    res: dict[str, Any] = {}
    for h in MC.HORIZONS:
        lh = [x for x in lignes if x.get("issue", {}).get(h) is not None and x["climatologie"][h] is not None]
        if not lh:
            continue
        ref = float(np.mean([brier(x["climatologie"][h], x["issue"][h]) for x in lh]))
        d: dict[str, Any] = {"n": len(lh), "brier_climatologie": ref,
                             "frequences_reelles": {c: float(np.mean([x["issue"][h] == c for x in lh]))
                                                    for c in CLASSES}}
        for m in METHODES:
            bm = float(np.mean([brier(x[m][h], x["issue"][h]) for x in lh]))
            pv = np.array([x[m][h]["vert"] for x in lh])
            rv = np.array([x["issue"][h] == "vert" for x in lh])
            fiab = []
            for a, z in ((0, .1), (.1, .2), (.2, .3), (.3, .5), (.5, 1.01)):
                k = (pv >= a) & (pv < z)
                if k.sum():
                    fiab.append({"tranche": f"{a:.1f}–{min(z, 1):.1f}", "n": int(k.sum()),
                                 "prevu": float(pv[k].mean()), "realise": float(rv[k].mean())})
            # référence parfaite (issue toujours identique, p. ex. jamais touché en 15 min) : compétence non définie
            d[m] = {"brier": bm, "competence": (1 - bm / ref) if ref > 1e-9 else None,
                    "prevu_moyen": {c: float(np.mean([x[m][h][c] for x in lh])) for c in CLASSES},
                    "fiabilite_vert": fiab}
        res[h] = d
    return res


def synthetique(n: int = 12000) -> np.ndarray:
    r = np.random.default_rng(3)
    vol = np.exp(np.convolve(r.normal(0, 0.3, n), np.ones(200) / 200, "same")) * 0.003
    c = 100 * np.exp(np.cumsum(r.normal(0, 1, n) * vol))
    o = np.r_[c[0], c[:-1]]
    return np.column_stack([np.arange(n) * 900_000, o, np.maximum(o, c) * (1 + vol / 3), np.minimum(o, c) *
                            (1 - vol / 3), c, np.ones(n)])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--markets", default=MARCHES)
    ap.add_argument("--root", default=os.environ.get("NELYQOR_MARKET_DATA", str(ROOT / "data" / "market")))
    ap.add_argument("--strategie", default="momentum")
    ap.add_argument("--trajectoires", type=int, default=MC.TRAJECTOIRES)
    ap.add_argument("--synthetique", action="store_true")
    ap.add_argument("--out", default="")
    a = ap.parse_args()
    donnees: dict[str, np.ndarray] = {}
    if a.synthetique:
        donnees = {"SYN": synthetique()}
        source = "synthétique (test du protocole, AUCUNE conclusion)"
    else:
        from backend.data.store import CandleStore
        st = CandleStore(a.root)
        for mk in [m.strip() for m in a.markets.split(",") if m.strip()]:
            try:
                df: pd.DataFrame = st.load_real(mk, "15m")
            except Exception:  # noqa: BLE001,S112
                continue
            if len(df) > FENETRE + 2000:
                donnees[mk] = np.column_stack([df.index.to_numpy(dtype="int64"),
                                               *(df[k].to_numpy(float) for k in ("open", "high", "low", "close",
                                                                                  "volume"))])
        source = "bougies 15 min réelles Bitvavo"
    if not donnees:
        print("Aucune donnée : étude impossible (aucun résultat inventé).")
        return 2
    t0 = time.process_time()
    toutes: list[dict[str, Any]] = []
    for mk, b in donnees.items():
        lignes = etudier_marche(b, a.strategie, a.trajectoires)
        coupe = b[FENETRE, 0] + PART_CHOIX * (b[-1, 0] - b[FENETRE, 0])
        for x in lignes:
            x["marche"], x["periode"] = mk, "choix" if x["ts"] < coupe else "jugement"
        toutes += lignes
        print(f"{mk}: {len(lignes)} origines", flush=True)
    res = {"source": source, "strategie": a.strategie, "trajectoires": a.trajectoires,
           "choix": resumer([x for x in toutes if x["periode"] == "choix"]),
           "jugement": resumer([x for x in toutes if x["periode"] == "jugement"]),
           "cpu_s": round(time.process_time() - t0, 1), "marches": {m: len(b) for m, b in donnees.items()}}
    if a.out:
        Path(a.out).write_text(json.dumps(res, ensure_ascii=False, indent=1))
    print(f"source : {source} ; CPU {res['cpu_s']} s")
    for per in ("choix", "jugement"):
        print(f"--- {per}")
        for h, d in res[per].items():
            comp = " ".join(f"{m}={d[m]['competence']:+.3f}" if d[m]["competence"] is not None
                            else f"{m}=non définie (issue triviale)" for m in METHODES)
            fr = d["frequences_reelles"]
            print(f"{h:6s} n={d['n']:4d} réel v/r/b={fr['vert']:.2f}/{fr['rouge']:.2f}/{fr['bleu']:.2f} "
                  f"prévu(blocs)={d['blocs']['prevu_moyen']['vert']:.2f}/{d['blocs']['prevu_moyen']['rouge']:.2f}/"
                  f"{d['blocs']['prevu_moyen']['bleu']:.2f} compétence {comp}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
