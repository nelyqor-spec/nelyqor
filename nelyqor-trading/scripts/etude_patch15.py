#!/usr/bin/env python3
"""PATCH 15c — étude comparative : stratégies d'origine (moteur actuel) contre stratégies par horizon.

Données RÉELLES Bitvavo (scripts/download_candles.py) ; aucune clé, aucun ordre. Protocole : backend/research/etude15.py.

  python scripts/etude_patch15.py --markets BTC-EUR,ETH-EUR,SOL-EUR,XRP-EUR,ADA-EUR --out reports-ci
  python scripts/etude_patch15.py --synthetique        # contrôle du programme seulement (AUCUNE valeur probante)
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

os.environ.setdefault("NELYQOR_ROLE", "lab")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pandas as pd  # noqa: E402

from backend.core.config import ROOT, load_strategy_params  # noqa: E402
from backend.research import etude15 as E  # noqa: E402
from backend.strategies.base import build_strategies  # noqa: E402
from backend.strategies.cycle import Regles  # noqa: E402
from backend.strategies.horizons import HORIZONS  # noqa: E402


def charger(root: str, markets: list[str], interval: str) -> dict[str, pd.DataFrame]:
    from backend.data.store import CandleStore
    st = CandleStore(root)
    out = {}
    for m in markets:
        try:
            df = st.load_real(m, interval)
        except Exception:  # noqa: BLE001 — marché absent : signalé dans le rapport
            continue
        if len(df):
            out[m] = df
    return out


def synthetique(markets: list[str], interval: str) -> dict[str, pd.DataFrame]:
    from backend.research.synthetic import synthetic_universe
    n = {"15m": 20000, "1h": 12000, "1d": 2500}[interval]
    data = synthetic_universe(markets, n, seed=11)
    facteur = {"15m": 0.25, "1h": 1.0, "1d": 24.0}[interval]
    for df in data.values():
        df.index = (df.index[0] + (df.index - df.index[0]) * facteur).astype("int64")
    return data


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--markets", default="BTC-EUR,ETH-EUR,SOL-EUR,XRP-EUR,ADA-EUR")
    ap.add_argument("--root", default=os.environ.get("NELYQOR_MARKET_DATA", str(ROOT / "data" / "market")))
    ap.add_argument("--out", default="reports")
    ap.add_argument("--synthetique", action="store_true")
    a = ap.parse_args()
    markets = a.markets.split(",")
    t0 = time.time()
    sources: dict[str, dict[str, pd.DataFrame]] = {}
    for iv in ("1h", "15m", "1d"):
        sources[iv] = synthetique(markets, iv) if a.synthetique else charger(a.root, markets, iv)
    anciennes = {s.name: s.signals for s in build_strategies(load_strategy_params())}
    familles: list[tuple[str, str, str, Regles, dict[str, Any]]] = [
        ("anciennes", "1h", "1h", Regles(), {f"ancienne_{k}": v for k, v in anciennes.items()})]
    for k, h in HORIZONS.items():
        familles.append((k, h.unite, h.source, h.regles, h.strategies))
    m_total = sum(len(f[4]) for f in familles)
    rapport: dict[str, Any] = {
        "version": "etude-patch15-4", "genere_ms": int(time.time() * 1000),
        "hypothese_drawdown": ("Résultats réalisés agrégés par bougie de sortie, sans valorisation des "
                               "positions ouvertes ni ordre intra-bougie : pas un drawdown de portefeuille."),
        "source": ("SYNTHÉTIQUE — contrôle du programme, AUCUNE valeur probante" if a.synthetique
                   else "RÉEL — API publique Bitvavo (bougies), aucune donnée reconstituée"),
        "protocole": E.__doc__, "strategies_examinees": m_total, "familles": {}}
    for nom, unite, src, regles, strats in familles:
        brut = sources.get(src) or {}
        data = {m: E.preparer(df, unite, src) for m, df in brut.items()}
        data = {m: d for m, d in data.items() if len(d) >= 300}
        if not data:
            rapport["familles"][nom] = {"disponible": False, "note": f"aucune donnée {src} suffisante"}
            continue
        pas_ms = {"15m": 900_000, "1h": 3_600_000, "4h": 14_400_000, "1d": 86_400_000}[unite]
        segments = E.bornes_communes(data, pas_ms)
        if not segments:
            rapport["familles"][nom] = {"disponible": False, "note": "pas de plage commune suffisante"}
            continue
        diag: dict[str, dict[str, dict[str, int]]] = {}
        diag_stress: dict[str, dict[str, dict[str, int]]] = {}
        res = E.evaluer(data, strats, regles, pas_ms=pas_ms, diagnostics=diag)
        deg = E.evaluer(data, strats, regles, degrade=True, pas_ms=pas_ms, diagnostics=diag_stress)
        sel = E.selection(res, m_total)
        n_m = len(data)
        bornes = {m: [int(d.index[0]), int(d.index[-1])] for m, d in data.items()}
        seg_bars = {seg: sum(int(((d.index >= lo) & (d.index < hi)).sum()) for d in data.values())
                    for seg, (lo, hi) in segments.items()}
        fam: dict[str, Any] = {"disponible": True, "unite": unite, "marches": bornes, "regles": regles.__dict__,
                               "segments_communs_ms": segments, "barres_observees": seg_bars,
                               "references": E.references(data, regles, pas_ms=pas_ms), "selection": sel, "strategies": {}}
        for s in strats:
            m = {seg: E.metriques(res[s][seg], regles, seg_bars[seg], n_m) for seg, _, _ in E.SEGMENTS}
            md = E.metriques(deg[s]["finale"], regles.degradees(), seg_bars["finale"], n_m)
            fam["strategies"][s] = {**m, "finale_degradee": md,
                                    "qualite_horloge": {"normal": diag[s], "stress": diag_stress[s]},
                                    "verdict": E.verdict(m["finale"], md, sel["strategies"][s]["validation"])}
        rapport["familles"][nom] = fam
    rapport["duree_s"] = round(time.time() - t0, 1)
    robustes = [s for f in rapport["familles"].values() for s, x in (f.get("strategies") or {}).items()
                if str(x.get("verdict", "")).startswith("avantage ROBUSTE")]
    rapport["conclusion"] = (f"{len(robustes)} stratégie(s) avec un avantage robuste : {', '.join(robustes)}. "
                             "Elles restent en OBSERVATION jusqu'à l'autorisation du propriétaire." if robustes else
                             "AUCUN avantage robuste démontré après frais, corrections des tests multiples et période "
                             "finale réservée. Recommandation : ne rien activer ; conserver les euros est la référence.")
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    tag = "synthetique" if a.synthetique else "bitvavo"
    (out / f"etude_patch15_{tag}.json").write_text(json.dumps(rapport, ensure_ascii=False, indent=1, default=str))
    (out / f"etude_patch15_{tag}.md").write_text(resume(rapport))
    print(resume(rapport))
    return 0


def _p(x: Any) -> str:
    return "—" if x is None else f"{x:+.3%}"


def resume(r: dict[str, Any]) -> str:
    li = [f"# Étude PATCH 15 — {r['source']}", "", f"Stratégies examinées : {r['strategies_examinees']} "
          f"(seuil t de construction corrigé des tests multiples).", ""]
    for nom, f in r["familles"].items():
        if not f.get("disponible"):
            li += [f"## {nom} — {f.get('note')}", ""]
            continue
        ref = f["references"]["finale"]
        li += [f"## {nom} ({f['unite']}, {len(f['marches'])} marchés)",
               f"Référence période finale : achat-conservation {_p(ref['achat_conservation_moyen'])} ; euros 0 %.", "",
               "| stratégie | n constr. | esp. constr. | t | n finale | esp. finale | P(≤0) | esp. dégradée | verdict |",
               "|---|---|---|---|---|---|---|---|---|"]
        for s, x in f["strategies"].items():
            c, fi, d = x["construction"], x["finale"], x["finale_degradee"]
            li.append(f"| {s} | {c.get('n', 0)} | {_p(c.get('esperance'))} | "
                      f"{'—' if c.get('t') is None else f'{c['t']:.2f}'} | {fi.get('n', 0)} | {_p(fi.get('esperance'))} | "
                      f"{(fi.get('incertitude') or {}).get('p_negative', '—')} | {_p(d.get('esperance'))} | {x['verdict']} |")
        li.append("")
    li += ["## Conclusion", r["conclusion"], ""]
    return "\n".join(li)


if __name__ == "__main__":
    raise SystemExit(main())
