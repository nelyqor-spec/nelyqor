"""PATCH 15 — chaîne de décision en 12 étapes pour les stratégies par horizon (OBSERVATION).

Chaque étape est explicite et peut conclure « aucun investissement ». Une proposition d'achat n'est produite que pour
une stratégie présente dans STRATEGIES_AUTORISEES (validation indépendante + autorisation du propriétaire) : la liste
est VIDE, donc cette chaîne ne fait aujourd'hui qu'expliquer ce qu'elle aurait examiné. Mêmes règles d'exécution
(`cycle.simuler`) que le laboratoire.
"""
from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from ..features.indicators import ema, rel_volume
from ..research.etude15 import regime
from ..strategies.cycle import estimer, seuil_tests_multiples, simuler
from ..strategies.horizons import HORIZONS, STRATEGIES_AUTORISEES, Horizon, atr_de

MIN_BOUGIES = 300


def _etape(n: int, nom: str, ok: bool | None, detail: str, **x: Any) -> dict[str, Any]:
    return {"etape": n, "nom": nom, "statut": "ok" if ok else "echec" if ok is False else "info", "detail": detail, **x}


def qualite(df: pd.DataFrame | None, pas_ms: int, now_ms: int) -> tuple[bool, str]:
    if df is None or len(df) < MIN_BOUGIES:
        return False, f"historique insuffisant ({0 if df is None else len(df)} bougies < {MIN_BOUGIES})"
    q = df.iloc[-50:]
    # Le cache conserve les bougies présentes sans insérer de lignes NaN.
    # Valider la grille évite de traiter deux lignes non consécutives comme deux bougies de suite.
    if np.any(np.diff(q.index.to_numpy(dtype="int64")) != pas_ms):
        return False, "grille irrégulière sur les 50 dernières bougies : trou, doublon ou ordre incorrect"
    if q[["open", "high", "low", "close"]].isna().any().any():
        return False, "trou dans les 50 dernières bougies : aucune décision sur une donnée absente"
    if ((q["high"] < q[["open", "close"]].max(axis=1)) | (q["low"] > q[["open", "close"]].min(axis=1))).any():
        return False, "bougies incohérentes récentes"
    age = now_ms - (int(df.index[-1]) + pas_ms)
    if age < 0:
        return False, "bougie non clôturée à l’instant de décision"
    if age > 2 * pas_ms:
        return False, f"dernière bougie trop ancienne ({age // 60_000} min) : un ancien cours n'est pas le cours actuel"
    return True, "complet, cohérent et à jour"


def evaluer(marche: str, donnees: dict[str, pd.DataFrame], spread_bps: float | None, volume_24h_eur: float | None,
            now_ms: int, limites: Any, autorisees: frozenset[str] = STRATEGIES_AUTORISEES,
            horizons: dict[str, Horizon] = HORIZONS) -> dict[str, Any]:
    etapes: list[dict[str, Any]] = []

    def fin(conclusion: str) -> dict[str, Any]:
        return {"marche": marche, "etapes": etapes, "conclusion": conclusion, "achat": False, "ts": now_ms}

    # 1. qualité des données
    qual = {k: qualite(donnees.get(h.unite), h.ms_barre, now_ms) for k, h in horizons.items()}
    utilisables = [k for k, (ok, _) in qual.items() if ok]
    etapes.append(_etape(1, "Qualité des données", bool(utilisables),
                         " ; ".join(f"{horizons[k].nom} : {d}" for k, (_, d) in qual.items())))
    if not utilisables:
        return fin("aucun investissement : aucune donnée exploitable")
    # 2. régime de marché
    reg = {k: str(regime(donnees[horizons[k].unite])[-1]) for k in utilisables}
    etapes.append(_etape(2, "Régime de marché", None, ", ".join(f"{horizons[k].nom} : {r}" for k, r in reg.items())))
    # 3. tendances multi-horizons
    tend = {}
    for k in utilisables:
        c = donnees[horizons[k].unite]["close"].to_numpy(float)
        e = ema(c, 50)
        tend[k] = "hausse" if e[-1] > e[-11] else "baisse"
    etapes.append(_etape(3, "Tendances multi-horizons", None, ", ".join(f"{horizons[k].nom} : {t}" for k, t in tend.items())))
    # 4. configurations présentes sur la dernière bougie CLÔTURÉE
    configs = []
    for k in utilisables:
        df = donnees[horizons[k].unite]
        for nom, f in horizons[k].strategies.items():
            sig = f(df)
            if sig.entry[-1]:
                configs.append((k, nom, sig))
    etapes.append(_etape(4, "Configurations", bool(configs),
                         ", ".join(n for _, n, _ in configs) or "aucune configuration d'entrée présente"))
    if not configs:
        return fin("aucun investissement : aucune configuration")
    # 5. volume et liquidité (plafonds existants du propriétaire)
    liq_ok = (spread_bps is not None and spread_bps <= float(limites.max_spread_bps)
              and volume_24h_eur is not None and volume_24h_eur >= float(limites.min_quote_volume_24h_eur))
    rv = {k: float(np.nan_to_num(rel_volume(donnees[horizons[k].unite]["volume"].to_numpy(float), 50)[-1]))
          for k, _, _ in configs}
    etapes.append(_etape(5, "Volume et liquidité", liq_ok, f"écart {spread_bps} pb, volume 24 h {volume_24h_eur} € ; "
                                                          f"volume relatif {', '.join(f'{v:.2f}' for v in rv.values())}"))
    if not liq_ok:
        return fin("aucun investissement : liquidité insuffisante ou inconnue")
    # 6-9. potentiel, coûts, comparaison, justification statistique (cycle complet, tests multiples)
    m = sum(len(horizons[k].strategies) for k in utilisables)
    seuil = seuil_tests_multiples(m)
    cand: list[dict[str, Any]] = []
    for k, nom, sig in configs:
        h, df = horizons[k], donnees[horizons[k].unite]
        nets = [p["net"] for p in simuler(df, sig, h.regles, fin=len(df) - 1, atr_v=atr_de(df))]  # même règles
        est = estimer(nets)
        qs: dict[int, Any] = dict(est.get("quantiles") or {})
        a_v = atr_de(df)
        prix = float(df["close"].iloc[-1])
        cand.append({"horizon": h.nom, "cle_horizon": k, "unite": h.unite, "prix": prix,
                     "stop": prix - h.regles.stop_atr * float(a_v[-1]) if a_v[-1] == a_v[-1] else None,
                     "strategie": nom, **{x: est.get(x) for x in ("n", "moyenne", "t", "borne_basse")},
                     "hausse_q90": qs.get(90), "baisse_q10": qs.get(10),
                     "couts": 2 * (h.regles.frais + h.regles.demi_ecart + h.regles.glissement)})
    etapes.append(_etape(6, "Potentiel de hausse / risque de baisse", None,
                         "; ".join(f"{c['strategie']} : q90 {c['hausse_q90']}, q10 {c['baisse_q10']}" for c in cand)))
    etapes.append(_etape(7, "Coûts", None, "; ".join(f"{c['strategie']} : aller-retour ≈ {c['couts']:.2%} (déduits)" for c in cand)))
    cand.sort(key=lambda c: -(c["borne_basse"] if c["borne_basse"] is not None else -1e9))
    etapes.append(_etape(8, "Comparaison des stratégies", None, " > ".join(c["strategie"] for c in cand)))
    just = [c for c in cand if (c["n"] or 0) >= 20 and (c["moyenne"] or 0) > 0 and (c["t"] or 0) >= seuil]
    etapes.append(_etape(9, "Justification statistique", bool(just),
                         f"seuil t = {seuil:.2f} ({m} hypothèses) ; " +
                         "; ".join(f"{c['strategie']} : n {c['n']}, t {c['t']}" for c in cand)))
    if not just:
        return fin("aucun investissement : aucun avantage net démontré")
    best = just[0]
    # 10. dimensionnement : plafonds existants uniquement
    etapes.append(_etape(10, "Taille", None, f"au plus {limites.max_position_fraction} de l'équité par position "
                                             "(plafond du propriétaire) ; aucun levier"))
    # 11. thèse
    etapes.append(_etape(11, "Thèse", None, f"{best['strategie']} ({best['horizon']}) : espérance {best['moyenne']}, "
                                           f"fourchette {best['baisse_q10']} … {best['hausse_q90']}"))
    # 12. surveillance de la validité
    etapes.append(_etape(12, "Surveillance", None, "stop ATR fixé à l'entrée, invalidation par signal de sortie, durée "
                                                   "maximale ; nouvel achat seulement après renouvellement"))
    if best["strategie"] not in autorisees:
        return {**fin("OBSERVATION : avantage apparent, mais stratégie non validée indépendamment ni autorisée par "
                      "le propriétaire — aucun achat"), "candidat": best}
    return {"marche": marche, "etapes": etapes, "conclusion": "achat proposé", "achat": True, "candidat": best,
            "ts": now_ms}
