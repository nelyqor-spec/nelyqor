"""Diagnostic de l'inactivité du moteur : REJEU du vrai moteur de décision (DecisionEngine) sur des bougies RÉELLES de
Bitvavo (API publique), heure par heure, avec 100 € fictifs. Rien n'est écrit dans une base de production : tout se
passe en mémoire, dans un portefeuille de rejeu isolé.

Compare : historique de 500 bougies (comportement d'origine) contre l'historique long, et les quatre profils.
Pour chaque configuration : transactions, résultat net après frais, baisse maximale, motifs de refus.

  python scripts/diagnostic_moteur.py --marches 12 --jours 30 --out reports/diagnostic_moteur.json
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tempfile
import time
from collections import Counter
from decimal import Decimal
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pandas as pd  # noqa: E402

from backend.analyse.explication import motif  # noqa: E402
from backend.core.config import HardLimits, load_strategy_params  # noqa: E402
from backend.core.num import D  # noqa: E402
from backend.market_data.models import MarketInfo  # noqa: E402
from backend.market_data.universe import MarketState  # noqa: E402
from backend.portfolio import profils as P  # noqa: E402
from backend.portfolio.decision import DecisionEngine, HeldPosition  # noqa: E402
from backend.strategies.base import build_strategies  # noqa: E402

H = 3_600_000
FEE = 0.0025
SLIP = 0.0005  # demi-écart + glissement par exécution (hypothèse prudente, carnets profonds des grands marchés)


def rejouer(data: dict[str, pd.DataFrame], infos: dict[str, MarketInfo], bars: int, profil: P.Profil | None,
            heures: list[int], capital: float = 100.0, etiquette: str = "") -> dict[str, Any]:
    params = load_strategy_params()
    de = DecisionEngine(build_strategies(params), HardLimits.load(), D("0.0025"), D("0.0015"),
                        params.get("risk_weights"))
    cash = capital
    pos: dict[str, dict[str, Any]] = {}
    trades: list[dict[str, Any]] = []
    motifs: Counter[str] = Counter()
    n_eval = n_sig = 0
    n_indep: list[int] = []
    montants: list[float] = []
    stats: list[tuple[str, str, float, float]] = []  # (stratégie, motif, espérance nette, borne basse)
    curve = []
    fees = 0.0
    for t in heures:
        px = {m: float(df.loc[t, "close"]) for m, df in data.items() if t in df.index}
        # ---- sorties (stop intra-bougie, puis décision de sortie du moteur) à l'ouverture suivante
        for m in list(pos):
            df = data[m]
            if t not in df.index:
                continue
            p = pos[m]
            row = df.loc[t]
            nxt = df.index[df.index > t]
            exit_px = None
            reason = ""
            if float(row["low"]) <= p["stop"]:
                exit_px, reason = min(float(row["open"]), p["stop"]) * (1 - SLIP), "stop"
            else:
                w = df.loc[:t].tail(bars)
                st = MarketState(infos[m], last_price=D(str(row["close"])), best_bid=D(str(row["close"])),
                                 best_ask=D(str(row["close"])))
                h = HeldPosition(m, D(str(p["qty"])), D(str(p["cost"] / p["qty"])), p["entry"], p["strategy"],
                                 D(str(p["stop"])), int((t - p["entry"]) // H))
                prop = de.evaluate_exit(infos[m], st, w, h)
                if prop.action == "vendre" and len(nxt):
                    exit_px, reason = float(df.loc[nxt[0], "open"]) * (1 - SLIP), prop.reasons[0]
            if exit_px is not None:
                gross = p["qty"] * exit_px
                fee = gross * FEE
                fees += fee
                cash += gross - fee
                trades.append({"marche": m, "strategie": p["strategy"], "entree": p["entry"], "sortie": t,
                               "net_eur": round(gross - fee - p["cost"], 4), "raison": reason})
                del pos[m]
        equity = cash + sum(pos[m]["qty"] * px.get(m, pos[m]["cost"] / pos[m]["qty"]) for m in pos)
        curve.append(equity)
        # ---- entrées : le vrai moteur de décision (profil, plafonds, minimums, J(f), comparateur)
        exposure = sum(pos[m]["qty"] * px.get(m, 0) for m in pos)
        for m, df in data.items():
            if t not in df.index or m in pos:
                continue
            w = df.loc[:t].tail(bars)
            if len(w) < 250:
                continue
            c = Decimal(str(round(float(w["close"].iloc[-1]), 8)))
            st = MarketState(infos[m], last_price=c, best_bid=c * Decimal("0.9997"), best_ask=c * Decimal("1.0003"))
            n_eval += 1
            props = de.evaluate_entry(infos[m], st, w, D(str(round(equity, 2))), D(str(round(cash, 2))),
                                      D(str(round(exposure, 2))), None, D(1_000_000), profil=profil)
            for pr in props:
                if pr.strategy == "-":
                    continue
                n_sig += 1
                n_indep.append(int(pr.details.get("n_signaux_independants") or 0))
                if pr.action != "acheter":
                    mo = motif(pr.reasons[-1] if pr.reasons else "")[0]
                    motifs[mo] += 1
                    if int(pr.details.get("n_signaux_independants") or 0) >= 20:
                        stats.append((pr.strategy, mo, float(pr.details.get("esperance_nette") or 0), float(pr.edge)))
                    continue
                nxt = df.index[df.index > t]
                if not len(nxt) or len(pos) >= 3:
                    motifs["limites"] += 1
                    continue
                amt = float(pr.amount_quote)
                buy_px = float(df.loc[nxt[0], "open"]) * (1 + SLIP)
                fee = amt * FEE
                if amt + fee > cash:
                    motifs["tresorerie"] += 1
                    continue
                fees += fee
                cash -= amt + fee
                pos[m] = {"qty": amt / buy_px, "cost": amt + fee, "entry": int(nxt[0]), "strategy": pr.strategy,
                          "stop": float(pr.details.get("stop") or buy_px * 0.9)}
                exposure += amt
                motifs["achat"] += 1
                montants.append(amt)
                break
    last = curve[-1] if curve else capital
    peak, mdd = capital, 0.0
    for v in curve:
        peak = max(peak, v)
        mdd = min(mdd, v / peak - 1)
    wins = [x for x in trades if x["net_eur"] > 0]
    return {"barres": bars, "profil": profil.nom if profil else "origine", "version": etiquette, "evaluations": n_eval,
            "ventes": len(trades), "gains_eur": round(sum(x["net_eur"] for x in wins), 4),
            "pertes_eur": round(sum(x["net_eur"] for x in trades if x["net_eur"] <= 0), 4),
            "rendement_net": round((last - capital) / capital, 5), "investi_total_eur": round(sum(montants), 2),
            "investi_moyen_eur": round(sum(montants) / len(montants), 2) if montants else 0.0,
            "signaux": n_sig, "achats": motifs.get("achat", 0), "allers_retours": len(trades),
            "gagnants": len(wins), "resultat_net_eur": round(last - capital, 4), "frais_eur": round(fees, 4),
            "baisse_max": round(mdd, 4), "positions_ouvertes_fin": len(pos),
            "signaux_independants_median": int(pd.Series(n_indep).median()) if n_indep else 0,
            "motifs": dict(motifs.most_common()), "transactions": trades[-20:], "esperances": _resume(stats)}


def _resume(stats: list[tuple[str, str, float, float]]) -> dict[str, Any]:
    """Espérance nette historique (après frais) des signaux refusés ayant au moins 20 signaux passés."""
    out: dict[str, Any] = {}
    for s in sorted({x[0] for x in stats}):
        xs = [x for x in stats if x[0] == s]
        m = pd.Series([x[2] for x in xs])
        out[s] = {"n": len(xs), "esperance_mediane": round(float(m.median()), 5),
                  "part_esperance_positive": round(float((m > 0).mean()), 3),
                  "motifs": dict(Counter(x[1] for x in xs))}
    j = [x[2] for x in stats if x[1] == "risque_trop_eleve"]
    out["_refus_objectif_J"] = {"n": len(j), "esperance_mediane": round(float(pd.Series(j).median()), 5) if j else None,
                                "esperance_max": round(max(j), 5) if j else None}
    return out


def frequences_krach(data: dict[str, pd.DataFrame]) -> dict[str, float]:
    """Fréquence empirique des variations sur 24 h (fenêtres glissantes, tous marchés) sous -10 % et -35 %."""
    r = pd.concat([(d["close"].shift(-24) / d["close"] - 1).dropna() for d in data.values()])
    return {"n_fenetres": int(len(r)), "sous_moins_10pc": round(float((r <= -0.10).mean()), 5),
            "sous_moins_35pc": round(float((r <= -0.35).mean()), 6),
            "poids_implicite_du_scenario_-35pc_pour_n=21": round(1 / 23, 4)}


async def charger(n: int, jours: int, bars: int, root: Path, rang: int = 0
                  ) -> tuple[dict[str, pd.DataFrame], dict[str, MarketInfo]]:
    from backend.data.downloader import download_market
    from backend.data.store import CandleStore
    from backend.market_data.bitvavo_rest import BitvavoREST

    rest = BitvavoREST()
    store = CandleStore(root)
    try:
        raw = {m["market"]: m for m in await rest.markets()}
        t24 = await rest.ticker_24h()
        vol = sorted(((float(x.get("volumeQuote") or 0), x["market"]) for x in t24
                      if str(x.get("market", "")).endswith("-EUR") and raw.get(x["market"], {}).get("status") == "trading"),
                     reverse=True)
        marches = [m for _, m in vol[rang:rang + n]]
        days = jours + bars // 24 + 3
        for m in marches:
            await download_market(rest, store, m, "1h", days, pause_s=0.1)
    finally:
        await rest.client.aclose()
    data = {m: store.load_real(m, "1h") for m in marches}
    return {m: d for m, d in data.items() if len(d)}, {m: MarketInfo.from_bitvavo(raw[m]) for m in marches}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--marches", type=int, default=12)
    ap.add_argument("--jours", type=int, default=30)
    ap.add_argument("--barres-longues", type=int, default=3000)
    ap.add_argument("--out", default="reports/diagnostic_moteur.json")
    ap.add_argument("--rang-debut", type=int, default=0, help="premier marché retenu (rang de volume) : 12 = inédits")
    ap.add_argument("--decalage-jours", type=int, default=0, help="fenêtre terminée il y a N jours (données inédites)")
    ap.add_argument("--avant-apres", action="store_true", help="PATCH 4 : chaque profil avant puis après correction")
    a = ap.parse_args()
    t0 = time.time()
    with tempfile.TemporaryDirectory() as tmp:
        data, infos = asyncio.run(charger(a.marches, a.jours + a.decalage_jours, a.barres_longues, Path(tmp),
                                          rang=a.rang_debut))
    end = min(int(d.index[-1]) for d in data.values()) - a.decalage_jours * 24 * H
    heures = list(range(end - a.jours * 24 * H, end + 1, H))
    data = {m: d.loc[:end] for m, d in data.items()}
    runs = [] if a.avant_apres else [rejouer(data, infos, 500, None, heures)]
    import dataclasses
    for nom in P.ORDER:
        if a.avant_apres:
            avant = dataclasses.replace(P.PROFILS[nom], t_min_reduit=None, arrondi_minimum=False)
            runs.append(rejouer(data, infos, a.barres_longues, avant, heures, etiquette="avant"))
            runs.append(rejouer(data, infos, a.barres_longues, P.PROFILS[nom], heures, etiquette="apres"))
        else:
            runs.append(rejouer(data, infos, a.barres_longues, P.PROFILS[nom], heures))
    out = {"genere": time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime()), "marches": sorted(data), "jours": a.jours,
           "fenetre": {"rang_debut": a.rang_debut, "decalage_jours": a.decalage_jours},
           "hypotheses": {"frais_preneur": FEE, "glissement": SLIP, "capital_eur": 100, "max_positions": 3},
           "resultats": runs, "krachs": frequences_krach(data), "duree_s": round(time.time() - t0, 1)}
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(out, ensure_ascii=False, indent=1))
    for r in runs:
        print(f"{r['profil']:>10} {r['version']:>5} barres={r['barres']:>5} signaux={r['signaux']:>5} achats={r['achats']:>3} "
              f"ventes={r['ventes']:>3} gains={r['gains_eur']:>7} pertes={r['pertes_eur']:>7} "
              f"rend={r['rendement_net']:>8} investi={r['investi_total_eur']:>7} (moy {r['investi_moyen_eur']}) "
              f"A/R={r['allers_retours']:>3} net={r['resultat_net_eur']:>8} € frais={r['frais_eur']:>6} "
              f"DD={r['baisse_max']:>7} n_indep_med={r['signaux_independants_median']:>3} motifs={r['motifs']}")
        print("    espérances :", json.dumps(r["esperances"], ensure_ascii=False))
    print("KRACHS :", json.dumps(out["krachs"], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
