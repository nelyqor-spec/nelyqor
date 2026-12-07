"""PATCH 23 (refonte) — Étude comparative de la FRÉQUENCE DE DÉCISION sur données réelles Bitvavo (laboratoire).

Question : le moteur décide sur des bougies 1 h clôturées à l'heure pleine (HH:00), donc tous les marchés en même
temps. Décider à n'importe quelle minute — sur la même stratégie, appliquée à une bougie d'une heure GLISSANTE qui se
termine à la minute de la décision — détecte-t-il plus tôt, et le résultat net après frais est-il meilleur ?

Matière : bougies 1 min réelles. La bougie « horaire glissante » qui se termine à la minute m regroupe les 60 bougies
1 min CLÔTURÉES de m − 59 à m (ouverture de m − 59, plus haut et plus bas des 60, clôture de m, volume cumulé). Elle est
complète à la décision : aucune bougie en formation n'est lue. Une minute sans transaction (absente chez Bitvavo) prend
la clôture précédente, volume nul — c'est exactement ce qui s'est passé sur le marché.

Pour chaque « phase » o (0 à 59 : minute de clôture dans l'heure), la suite des bougies glissantes de phase o est une
suite horaire ordinaire (décalée de o minutes) : les stratégies ACTIVES du moteur et `cycle.simuler` (latence d'une
minute ici, frais preneur 0,25 % par ordre, demi-écart, glissement, stop ATR, durée maximale) s'y appliquent sans
aucune modification. Les paramètres des stratégies ne sont pas réajustés.

Configurations comparées (mêmes données, même période) :
- moteur_actuel        : phase 0 (HH:00) avec la garde statistique du moteur (≥ 20 cycles passés, espérance > 0,
                         t ≥ 3,95 calculé sur les seuls cycles TERMINÉS avant la décision) ;
- horaire              : phase 0, sans garde ;
- 15_min, 5_min, 1_min : décision à chaque minute multiple de 15, 5 ou 1 (phases correspondantes), sans garde ;
- multi_horizons_*     : décision chaque minute + confirmations courtes (5 et 15 min) et filtre anti-retard, variantes
                         PRÉ-ENREGISTRÉES ci-dessous, choisies sur la période de choix seulement ;
- *_garde              : chaque cadence avec la garde statistique du moteur.

Une seule position à la fois par marché et par stratégie (dans chaque configuration). Validation chronologique :
60 % premiers jours = choix, 40 % suivants = jugement ; les chiffres de jugement ne servent à aucun réglage.

  python scripts/etude_cadence.py --markets BTC-EUR,ETH-EUR --out etude_cadence.json
  python scripts/etude_cadence.py --synthetique    (test du protocole, aucune conclusion)
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.core.config import load_strategy_params  # noqa: E402
from backend.strategies.base import Signals, build_strategies  # noqa: E402
from backend.strategies.cycle import Regles, simuler  # noqa: E402

M = 60_000
H = 3_600_000
REGLES = Regles(frais=0.0025, demi_ecart=0.001, glissement=0.001)
PART_CHOIX = 0.6
SEUIL_T, MIN_CYCLES = 3.95, 20
CADENCES = {"horaire": 60, "15_min": 15, "5_min": 5, "1_min": 1}
# variantes multi-horizons PRÉ-ENREGISTRÉES (aucune autre n'est essayée)
VARIANTES_MH = {
    "multi_horizons_confirmation": {"confirmation": True, "anti_retard": None},
    "multi_horizons_anti_retard": {"confirmation": False, "anti_retard": 1.0},
    "multi_horizons_complet": {"confirmation": True, "anti_retard": 1.0},
}
MARCHES = "BTC-EUR,ETH-EUR,SOL-EUR,XRP-EUR,ADA-EUR,DOGE-EUR,LINK-EUR,AVAX-EUR"


def grille_minutes(df: pd.DataFrame) -> tuple[pd.DataFrame, int]:
    """Grille complète de minutes ; minute absente = aucune transaction : prix inchangé, volume nul."""
    idx = np.arange(int(df.index[0]), int(df.index[-1]) + M, M, dtype="int64")
    g = df.reindex(idx)
    manquantes = int(g["close"].isna().sum())
    g["close"] = g["close"].ffill()
    for k in ("open", "high", "low"):
        g[k] = g[k].fillna(g["close"])
    g["volume"] = g["volume"].fillna(0.0)
    return g, manquantes


def glissantes(g: pd.DataFrame) -> pd.DataFrame:
    """Bougie d'une heure se terminant à CHAQUE minute (60 bougies 1 min clôturées). Index = ouverture (ms)."""
    out = pd.DataFrame({"open": g["open"].shift(59), "high": g["high"].rolling(60).max(),
                        "low": g["low"].rolling(60).min(), "close": g["close"],
                        "volume": g["volume"].rolling(60).sum()}, index=g.index)
    out["fin_ms"] = g.index.to_numpy(dtype="int64") + M                   # clôture de la bougie glissante
    out.index = pd.Index(g.index.to_numpy(dtype="int64") - 59 * M)
    return out.iloc[59:]


def phase(gl: pd.DataFrame, o: int) -> pd.DataFrame:
    """Suite horaire dont les bougies se clôturent à la minute o de chaque heure."""
    sel = ((gl["fin_ms"].to_numpy(dtype="int64") // M) % 60) == o
    return gl[sel]


def confirmations(g: pd.DataFrame) -> dict[str, np.ndarray]:
    """Confirmations courtes CONNUES à la clôture de chaque minute (bougies 5 et 15 min clôturées seulement)."""
    out: dict[str, np.ndarray] = {}
    t = g.index.to_numpy(dtype="int64")
    for n in (5, 15):
        pas = n * M
        grp = t // pas
        c = g["close"].groupby(grp).last()
        compl = g["close"].groupby(grp).size() == n
        c = c[compl]
        hausse = (c > c.ewm(span=20, adjust=False).mean()).to_numpy()
        fin = c.index.to_numpy(dtype="int64") * pas + pas          # clôture de la bougie courte
        idx = np.searchsorted(fin, t + M, side="right") - 1        # dernière bougie courte CLÔTURÉE à la minute
        ok = idx >= 20
        v = np.zeros(len(t), dtype=bool)
        v[ok] = hausse[idx[ok]]
        out[f"hausse_{n}m"] = v
    # anti-retard : hausse des 30 dernières minutes, en multiples de l'ATR horaire (14 h) — connu à la minute
    c = g["close"].to_numpy(dtype=float)
    r30 = np.full(len(c), np.nan)
    r30[30:] = c[30:] / c[:-30] - 1
    tr = (g["high"].rolling(60).max() - g["low"].rolling(60).min()) / g["close"]
    atr_h = tr.rolling(60 * 14).mean().to_numpy()
    out["hausse_30m_en_atr"] = r30 / atr_h
    return out


def _garde(cycles: list[dict[str, Any]], i: int) -> bool:
    """Garde du moteur : cycles TERMINÉS avant la décision (sortie < i), ≥ 20, espérance > 0, t ≥ 3,95."""
    x = np.asarray([cy["net"] for cy in cycles if cy["sortie"] < i], dtype=float)
    if len(x) < MIN_CYCLES:
        return False
    m, sd = float(x.mean()), float(x.std(ddof=1))
    return m > 0 and sd > 0 and m / (sd / np.sqrt(len(x))) >= SEUIL_T


def candidats_marche(g: pd.DataFrame, strategies: list[Any]) -> dict[str, Any]:
    """Pour chaque stratégie et chaque phase : signaux à la minute et positions simulées (avec la garde)."""
    gl = glissantes(g)
    conf = confirmations(g)
    t_min = g.index.to_numpy(dtype="int64")
    res: dict[str, Any] = {}
    for s in strategies:
        signal_minute = np.zeros(len(g), dtype=bool)
        positions = []
        for o in range(60):
            df = phase(gl, o)
            if len(df) < 300:
                continue
            sg = s.signals(df.drop(columns="fin_ms"))
            fin = df["fin_ms"].to_numpy(dtype="int64")
            pos_min = np.searchsorted(t_min, fin - M)                  # minute de clôture de chaque bougie
            signal_minute[pos_min[sg.entry]] = True
            cyc = simuler(df.drop(columns="fin_ms"), Signals(sg.entry, sg.exit, sg.strength, sg.max_bars), REGLES)
            for cy in cyc:
                i = cy["signal"]
                m_dec = int(pos_min[i])
                positions.append({"decision_ms": int(fin[i]), "sortie_ms": int(fin[min(cy["sortie"], len(fin) - 1)]),
                                  "phase": o, "net": cy["net"], "garde": _garde(cyc, i), "minute": m_dec,
                                  "conf": bool(conf["hausse_5m"][m_dec] and conf["hausse_15m"][m_dec]),
                                  "retard_atr": float(conf["hausse_30m_en_atr"][m_dec])})
        positions.sort(key=lambda p: p["decision_ms"])
        res[s.name] = {"signal_minute": signal_minute, "positions": positions}
    return res


def delais(signal_minute: np.ndarray, t_min: np.ndarray, cadence: int, close: np.ndarray) -> dict[str, Any]:
    """Épisodes de signal (à la minute) et délai de détection d'une décision alignée toutes les `cadence` minutes."""
    s = signal_minute
    debut = s & ~np.r_[False, s[:-1]]
    ep = np.cumsum(debut)
    aligne = ((t_min + M) // M) % cadence == 0                       # minute de clôture multiple de la cadence
    det = s & aligne
    n_ep = int(debut.sum())
    if not n_ep:
        return {"episodes": 0, "detectes": 0, "delai_moyen_min": None, "hausse_avant_detection": None}
    idx_debut = np.flatnonzero(debut)
    d = pd.Series(np.flatnonzero(det)).groupby(ep[det]).min()
    d = d[d.index > 0]
    dep = idx_debut[d.index.to_numpy() - 1]
    retard = d.to_numpy() - dep
    hausse = close[d.to_numpy()] / close[dep] - 1
    return {"episodes": n_ep, "detectes": int(len(d)), "delai_moyen_min": round(float(retard.mean()), 2),
            "delai_median_min": float(np.median(retard)),
            "hausse_avant_detection": round(float(hausse.mean()), 6)}


def selection(positions: list[dict[str, Any]], cadence: int, garde: bool, mh: dict[str, Any] | None) -> dict[str, Any]:
    """Positions RÉELLEMENT prises par une configuration : décisions alignées sur la cadence, une position à la fois."""
    acceptees, refus = [], {"position_ouverte": 0, "garde": 0, "confirmation": 0, "anti_retard": 0}
    libre = -1
    for p in positions:
        if (p["phase"] % cadence) != 0:
            continue
        if mh is not None:
            if mh["confirmation"] and not p["conf"]:
                refus["confirmation"] += 1
                continue
            if mh["anti_retard"] is not None and not (p["retard_atr"] == p["retard_atr"]
                                                      and p["retard_atr"] < mh["anti_retard"]):
                refus["anti_retard"] += 1
                continue
        if garde and not p["garde"]:
            refus["garde"] += 1
            continue
        if p["decision_ms"] < libre:
            refus["position_ouverte"] += 1
            continue
        acceptees.append(p)
        libre = p["sortie_ms"]
    return {"acceptees": acceptees, "refus": refus}


def metriques(trades: list[dict[str, Any]], jours: float) -> dict[str, Any]:
    if not trades:
        return {"transactions": 0, "par_jour": 0.0, "reussite": None, "esperance_nette": None, "somme_nette": 0.0,
                "perte_max_cumulee": 0.0, "faux_signaux": 0, "t": None}
    x = np.asarray([t["net"] for t in sorted(trades, key=lambda t: t["sortie_ms"])], dtype=float)
    cum = np.cumsum(x)
    dd = float((np.maximum.accumulate(np.r_[0.0, cum])[1:] - cum).max())
    sd = float(x.std(ddof=1)) if len(x) > 1 else None
    return {"transactions": len(x), "par_jour": round(len(x) / jours, 2) if jours else None,
            "reussite": round(float((x > 0).mean()), 4), "esperance_nette": round(float(x.mean()), 6),
            "somme_nette": round(float(x.sum()), 4), "perte_max_cumulee": round(dd, 4),
            "faux_signaux": int((x <= 0).sum()),
            "t": round(float(x.mean()) / (sd / np.sqrt(len(x))), 2) if sd else None}


def configurations() -> dict[str, dict[str, Any]]:
    cf: dict[str, dict[str, Any]] = {"moteur_actuel": {"cadence": 60, "garde": True, "mh": None}}
    for nom, c in CADENCES.items():
        cf[nom] = {"cadence": c, "garde": False, "mh": None}
        if nom != "horaire":
            cf[f"{nom}_garde"] = {"cadence": c, "garde": True, "mh": None}
    for nom, v in VARIANTES_MH.items():
        cf[nom] = {"cadence": 1, "garde": False, "mh": v}
        cf[f"{nom}_garde"] = {"cadence": 1, "garde": True, "mh": v}
    return cf


def cout_evaluation(strategies: list[Any], g: pd.DataFrame) -> float:
    """Coût mesuré d'UNE évaluation d'un marché (6 stratégies sur 400 bougies horaires), en millisecondes."""
    df = phase(glissantes(g), 0).drop(columns="fin_ms").iloc[-400:]
    t0 = time.perf_counter()
    for _ in range(20):
        for s in strategies:
            s.signals(df)
    return (time.perf_counter() - t0) / 20 * 1000


def etudier(donnees: dict[str, pd.DataFrame], strategies: list[Any]) -> dict[str, Any]:
    cf = configurations()
    agg: dict[str, dict[str, Any]] = {k: {"choix": [], "jugement": [], "refus": {}, "candidats": 0} for k in cf}
    det: dict[int, list[dict[str, Any]]] = {c: [] for c in (60, 15, 5, 1)}
    jours_c = jours_j = 0.0
    couverture, couts = {}, []
    for mk, df in donnees.items():
        g, manq = grille_minutes(df)
        t_min = g.index.to_numpy(dtype="int64")
        coupe = int(t_min[0] + PART_CHOIX * (t_min[-1] - t_min[0]))
        jours_c += (coupe - t_min[0]) / 86_400_000
        jours_j += (t_min[-1] - coupe) / 86_400_000
        couverture[mk] = {"debut": str(pd.Timestamp(int(t_min[0]), unit="ms"))[:16],
                          "fin": str(pd.Timestamp(int(t_min[-1]), unit="ms"))[:16], "minutes": len(g),
                          "minutes_sans_transaction": manq}
        couts.append(cout_evaluation(strategies, g))
        cand = candidats_marche(g, strategies)
        close = g["close"].to_numpy(dtype=float)
        for s_nom, r in cand.items():
            for c in det:
                det[c].append(delais(r["signal_minute"], t_min, c, close))
            for nom, conf in cf.items():
                sel = selection(r["positions"], conf["cadence"], conf["garde"], conf["mh"])
                a = agg[nom]
                a["candidats"] += sum(1 for p in r["positions"] if p["phase"] % conf["cadence"] == 0)
                for k, v in sel["refus"].items():
                    a["refus"][k] = a["refus"].get(k, 0) + v
                for p in sel["acceptees"]:
                    a["choix" if p["decision_ms"] < coupe else "jugement"].append({**p, "marche": mk, "strategie": s_nom})
    detection = {}
    for c, lst in det.items():
        ep = sum(x["episodes"] for x in lst)
        dt = sum(x["detectes"] for x in lst)
        pond = [(x["delai_moyen_min"], x["detectes"], x["hausse_avant_detection"]) for x in lst if x["detectes"]]
        detection[c] = {"episodes_de_signal": ep, "detectes": dt,
                        "delai_moyen_min": round(sum(a * b for a, b, _ in pond) / dt, 2) if dt else None,
                        "hausse_moyenne_avant_detection": round(sum(h * b for _, b, h in pond) / dt, 6) if dt else None}
    cout_ms = float(np.mean(couts)) if couts else 0.0
    out = {}
    for nom, conf in cf.items():
        a = agg[nom]
        evals_jour = 171 * 24 * 60 / conf["cadence"]                   # 171 marchés éligibles (situation constatée)
        out[nom] = {"cadence_min": conf["cadence"], "garde_statistique": conf["garde"], "multi_horizons": conf["mh"],
                    "opportunites_candidates": a["candidats"], "refus": a["refus"],
                    "acceptees": len(a["choix"]) + len(a["jugement"]),
                    "periode_choix": metriques(a["choix"], jours_c), "periode_jugement": metriques(a["jugement"], jours_j),
                    "detection": detection[conf["cadence"]],
                    "cpu_estime_s_par_jour_171_marches": round(evals_jour * cout_ms / 1000, 1),
                    "heures_des_achats": _heures(a["choix"] + a["jugement"])}
    # choix multi-horizons : UNIQUEMENT sur la période de choix (borne basse moyenne − 1 erreur type)
    def bb(m: dict[str, Any]) -> float:
        if not m["transactions"] or m["t"] is None or m["t"] == 0:
            return -1.0
        return m["esperance_nette"] - m["esperance_nette"] / m["t"]
    mh = [k for k in out if k.startswith("multi_horizons")]
    retenue = max(mh, key=lambda k: bb(out[k]["periode_choix"])) if mh else None
    return {"configurations": out, "multi_horizons_retenue_sur_la_periode_de_choix": retenue,
            "multi_horizons_retenue_positive_au_choix": bool(retenue and bb(out[retenue]["periode_choix"]) > 0),
            "couverture": couverture, "cout_evaluation_marche_ms": round(cout_ms, 2),
            # jours-marché CUMULÉS (somme sur les marchés) : base de « par_jour » (transactions par marché et par jour)
            "jours_marche": {"choix": round(float(jours_c), 1), "jugement": round(float(jours_j), 1)}}


def _heures(trades: list[dict[str, Any]]) -> dict[str, Any]:
    """Répartition des achats par minute dans l'heure : synchronisation (tout à HH:00) ou étalement."""
    if not trades:
        return {"n": 0}
    mn = np.asarray([(p["decision_ms"] // M) % 60 for p in trades])
    meme = pd.Series([p["decision_ms"] for p in trades]).value_counts()
    return {"n": len(mn), "part_a_l_heure_pleine": round(float((mn == 0).mean()), 4),
            "minutes_distinctes": int(len(set(mn.tolist()))),
            "achats_simultanes_max": int(meme.max()), "part_achats_groupes": round(float((meme[meme > 1].sum()) / len(mn)), 4)}


def charger(root: str, marches: list[str]) -> dict[str, pd.DataFrame]:
    from backend.data.store import CandleStore
    st = CandleStore(root)
    out = {}
    for m in marches:
        try:
            out[m] = st.load_real(m, "1m")
        except Exception:  # noqa: BLE001,S112 — marché absent : visible dans la couverture
            continue
    return out


def synthetique(marches: list[str], jours: int = 40, seed: int = 11) -> dict[str, pd.DataFrame]:
    rng = np.random.default_rng(seed)
    out = {}
    for m in marches:
        n = 1440 * jours
        ts = 1_760_000_000_000 - 1_760_000_000_000 % H + np.arange(n, dtype="int64") * M
        c = 100 * np.exp(np.cumsum(rng.normal(0, 0.0012, n)))
        o = np.r_[c[0], c[:-1]]
        df = pd.DataFrame({"open": o, "high": np.maximum(o, c) * 1.0004, "low": np.minimum(o, c) * 0.9996, "close": c,
                           "volume": rng.uniform(1, 5, n)}, index=pd.Index(ts))
        out[m] = df.drop(index=df.index[rng.random(n) < 0.03])        # minutes sans transaction, comme sur Bitvavo
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--markets", default=MARCHES)
    ap.add_argument("--root", default=os.environ.get("NELYQOR_MARKET_DATA", str(ROOT / "data" / "market")))
    ap.add_argument("--synthetique", action="store_true")
    ap.add_argument("--out", default="etude_cadence.json")
    a = ap.parse_args()
    t0 = time.time()
    mk = a.markets.split(",")
    donnees = synthetique(mk[:2]) if a.synthetique else charger(a.root, mk)
    strategies = build_strategies(load_strategy_params())
    r = etudier(donnees, strategies)
    r["source"] = ("SYNTHÉTIQUE (test du protocole, aucune conclusion)" if a.synthetique
                   else "HISTORIQUE RÉEL — API publique Bitvavo, bougies 1 min")
    r["protocole"] = {"couts": REGLES.__dict__, "part_choix": PART_CHOIX, "garde": f"≥ {MIN_CYCLES} cycles, t ≥ {SEUIL_T}",
                      "variantes_multi_horizons": VARIANTES_MH, "activation": "AUCUNE : laboratoire uniquement"}
    r["duree_s"] = round(time.time() - t0, 1)
    Path(a.out).write_text(json.dumps(r, indent=1, default=str))
    print(f"Source : {r['source']} ; {len(donnees)} marchés ; {r['duree_s']} s ; jours-marché cumulés {r['jours_marche']}")
    print(f"Coût mesuré d'une évaluation (6 stratégies, 1 marché) : {r['cout_evaluation_marche_ms']} ms")

    def pc(x: Any) -> str:
        return "—" if x is None else f"{100 * x:+.3f} %"
    for k, v in r["configurations"].items():
        c, j, d = v["periode_choix"], v["periode_jugement"], v["detection"]
        print(f"{k:38s} cand={v['opportunites_candidates']:6d} acc={v['acceptees']:5d} | choix n={c['transactions']:5d} "
              f"{pc(c['esperance_nette'])} | jugement n={j['transactions']:5d} {pc(j['esperance_nette'])} "
              f"réussite={j['reussite']} somme={j['somme_nette']} pmax={j['perte_max_cumulee']} | délai "
              f"{d['delai_moyen_min']} min | heure pleine {v['heures_des_achats'].get('part_a_l_heure_pleine')}")
    print("Multi-horizons retenue par la période de choix :", r["multi_horizons_retenue_sur_la_periode_de_choix"],
          "(positive au choix)" if r["multi_horizons_retenue_positive_au_choix"] else "(NON positive au choix)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
