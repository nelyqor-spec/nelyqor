#!/usr/bin/env python3
"""PATCH 20 — étude comparative des 8 stratégies professionnelles EXPÉRIMENTALES (backend/strategies/pro.py).

Données (jamais inventées) :
- bougies 15 min et 1 h RÉELLES de l'API publique Bitvavo (scripts/download_candles.py) ;
- TRANSACTIONS publiques réelles Bitvavo (scripts/collect_microstructure.py history), seulement sur la courte période
  collectée : les variantes « flux » (delta, CVD, absorption, grosses transactions) ne sont évaluées que là ;
- AUCUN historique de carnet d'ordres n'existe : le déséquilibre du carnet n'est pas testé rétrospectivement.

Protocole (fixé avant la mesure) :
- date de séparation UNIQUE D = 60 % de l'historique BTC-EUR 15 min : CALIBRATION avant D (choix des paramètres dans une
  petite grille par stratégie, critère : rendement du portefeuille à risque comparable), VALIDATION après D (jugement) ;
- PROSPECTIF : les règles et la sélection par régime sont figées dans reports/patch20/preenregistrement.json (empreinte
  SHA-256 du module) ; `--depuis <ms>` n'évalue que les signaux postérieurs au gel (aucun résultat tant que du temps
  réel ne s'est pas écoulé) ;
- signal à la clôture, exécution à l'OUVERTURE suivante (latence 15 min en 15 min), frais preneur 0,25 % par ordre,
  demi-écart 0,10 % et glissement 0,10 % par ordre ; robustesse : conditions DÉGRADÉES (`Regles.degradees` : frais
  × 1,6, écart et glissement × 3, latence + 1 bougie) ; stop STRUCTUREL de la stratégie (borné 0,5–5 ATR) ; stop et
  sortie dans la même bougie : stop supposé ; trou de données : entrée indéterminée ;
- portefeuille 1 000 € (montant au centime inférieur, minimum d'ordre 5 € — ordre protégeable Bitvavo —, une position
  par marché, exposition ≤ 90 %, position ≤ 35 %), dimensionnements notionnel (10 %) et risque comparable (0,5 % au stop) ;
- occurrences INDÉPENDANTES : trades distincts ET journées distinctes (grappes) ; intervalle de confiance par
  bootstrap des JOURNÉES ; < 100 → signalé « insuffisant » (≥ 100 n'est pas une preuve) ;
- comparaisons : robot actuel (A1 tous signaux, A2 filtre statistique du moteur), liquidités, achat-conservation
  (panier équipondéré des marchés et BTC seul, frais d'achat et de vente compris) ;
- combinaisons : sélection par régime (pré-enregistrée), toutes simultanément, confirmation multi-unités (H4 et jour
  au-dessus de leur EMA 50 : approximation, PAS les 21 horizons du moteur d'essai), confirmation par le flux réel.
Aucune règle du moteur n'est modifiée ; aucune stratégie n'est activée.

  python scripts/etude_patch20.py --out ../etude_patch20.json
  python scripts/etude_patch20.py --synthetique   # contrôle du programme (AUCUNE valeur probante)
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

os.environ.setdefault("NELYQOR_ROLE", "lab")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from etude_bollinger import MARCHES, filtre_moteur, portefeuille, regimes_btc  # noqa: E402

from backend.core.config import ROOT, load_strategy_params  # noqa: E402
from backend.features import indicators as ind  # noqa: E402
from backend.models.regime_pro import regime_marche, superieur, vers_base  # noqa: E402
from backend.strategies import pro  # noqa: E402
from backend.strategies.base import MeanReversion, build_strategies  # noqa: E402
from backend.strategies.cycle import Regles, simuler  # noqa: E402

Q, H = 900_000, 3_600_000
BASE = Regles(demi_ecart=0.001, glissement=0.001, rejeter_stop_franchi=True, stop_mode="signal")
PAIRES = ("BTC-EUR,ETH-EUR,SOL-EUR,XRP-EUR,ADA-EUR,DOGE-EUR,LTC-EUR,LINK-EUR,AVAX-EUR,BCH-EUR").split(",")
GRILLE: dict[str, list[dict[str, Any]]] = {
    "break_retest": [{"tf_niveau": H}, {"tf_niveau": 4 * H}, {"tf_niveau": 24 * H}],
    "liquidity_sweep": [{"n_creux": 48}, {"n_creux": 96}],
    "vwap_pullback": [{"vol_min": 1.0}, {"vol_min": 1.5}],
    "opening_range": [{"compression": True}, {"compression": False}],
    "volume_profile": [{"n_profil": 96}, {"n_profil": 192}],
    "mean_reversion_pro": [{"rsi_max": 25.0}, {"rsi_max": 30.0}],
    "momentum_squeeze": [{"_sortie": "standard"}, {"_sortie": "suiveur_active"}],
    "paires": [{"z_entree": 2.0}, {"z_entree": 2.5}],
}
MODULE = Path(__file__).resolve().parents[1] / "backend" / "strategies" / "pro.py"
PREENREG = Path(__file__).resolve().parents[1] / "reports" / "patch20" / "preenregistrement.json"


def charger(root: str, markets: list[str], unite: str, minimum: int) -> dict[str, pd.DataFrame]:
    from backend.data.store import CandleStore
    st = CandleStore(root)
    out = {}
    for m in markets:
        try:
            df = st.load_real(m, unite)
        except Exception:  # noqa: BLE001,S112 — marché absent : visible dans la couverture du rapport
            continue
        if len(df) >= minimum:
            out[m] = df
    return out


def charger_transactions(root: str, markets: list[str]) -> dict[str, pd.DataFrame]:
    out = {}
    for m in markets:
        p = Path(root).parent / "micro" / "trades" / f"{m}.parquet"
        if p.exists():
            t = pd.read_parquet(p)
            if len(t) >= 1000:
                out[m] = t
    return out


def synthetique(markets: list[str], pas: int, n: int) -> dict[str, pd.DataFrame]:
    from backend.research.synthetic import synthetic_universe
    data = synthetic_universe(markets, n, seed=29)
    for df in data.values():
        df.index = (1_700_000_000_000 // pas * pas + np.arange(len(df)) * pas).astype("int64")
    return data


def enrichir(mk: str, df: pd.DataFrame, cyc: list[dict[str, Any]], a_v: np.ndarray, r: Regles,
             reg_pro: np.ndarray, reg_btc: pd.Series | None, nom: str, pas: int) -> list[dict[str, Any]]:
    idx = df.index.to_numpy(dtype=np.int64)
    h, lo, c = (df[k].to_numpy(float) for k in ("high", "low", "close"))
    co = r.demi_ecart + r.glissement
    rebond_n = max(1, 24 * H // pas)
    out = []
    for x in cyc:
        e, j, i, px = x["entree"], x["sortie"], x["signal"], x["px_entree"]
        base = px * (1 + x["frais_entree"])
        mfe = float(np.nanmax(h[e:j + 1])) * (1 - co) * (1 - r.frais) / base - 1
        mae = float(np.nanmin(lo[e:j + 1])) * (1 - co) * (1 - r.frais) / base - 1
        perte_stop = 1 - x["stop_initial"] * (1 - co) * (1 - r.frais) / base
        apres = c[j + 1:j + 1 + rebond_n]
        sortie_mid = x["px_sortie_reste"] / (1 - co)
        out.append({"marche": mk, "strategie": nom, "ts_signal": int(idx[i]), "ts_entree": int(idx[e]),
                    "ts_sortie": int(idx[j]), "net": x["net"], "raison": x["raison"], "barres": x["barres"],
                    "mfe_net": mfe, "mae_net": mae, "perte_au_stop": float(max(perte_stop, 1e-4)),
                    "rebond_apres_sortie": bool(x["raison"] == "stop" and len(apres) and
                                                np.nanmax(apres) >= sortie_mid + float(a_v[i])),
                    "cout_frac": float(x["frais_entree"] + r.frais * (1 + x["brut"]) + 2 * co),
                    "regime_pro": str(reg_pro[i]),
                    "regime": None if reg_btc is None else str(reg_btc.asof(idx[i]))})
    return out


def bootstrap_jours(liste: list[dict[str, Any]], n_tirages: int = 2000, seed: int = 7) -> tuple[float, float] | None:
    if len(liste) < 10:
        return None
    jours = pd.Series([x["net"] for x in liste], index=[x["ts_entree"] // (24 * H) for x in liste])
    g = jours.groupby(level=0).agg(["sum", "count"])
    s, k = g["sum"].to_numpy(), g["count"].to_numpy()
    rng = np.random.default_rng(seed)
    tir = rng.integers(0, len(g), size=(n_tirages, len(g)))
    moy = s[tir].sum(axis=1) / k[tir].sum(axis=1)
    return float(np.quantile(moy, 0.05)), float(np.quantile(moy, 0.95))


def statistiques(liste: list[dict[str, Any]]) -> dict[str, Any]:
    if not liste:
        return {"trades": 0}
    net = np.asarray([x["net"] for x in liste])
    mfe, mae = np.asarray([x["mfe_net"] for x in liste]), np.asarray([x["mae_net"] for x in liste])
    r = net / np.asarray([x["perte_au_stop"] for x in liste])
    stops = [x for x in liste if x["raison"] == "stop"]
    jours = len({x["ts_entree"] // (24 * H) for x in liste})
    par_reg: dict[str, Any] = {}
    for cle in ("regime_pro", "regime"):
        for g in sorted({str(x[cle]) for x in liste}):
            sel = net[[str(x[cle]) == g for x in liste]]
            par_reg.setdefault(cle, {})[g] = {"trades": int(len(sel)), "esperance": float(sel.mean())}
    return {"trades": int(len(net)), "journees_independantes": jours,
            "occurrences_suffisantes": bool(len(net) >= 100 and jours >= 100),
            "esperance_nette": float(net.mean()), "mediane_nette": float(np.median(net)),
            "ic90_bootstrap_journees": bootstrap_jours(liste),
            "t": float(net.mean() / (net.std(ddof=1) / np.sqrt(len(net)))) if len(net) > 2 and net.std() > 0 else None,
            "gagnants": float((net > 0).mean()), "esperance_en_R": float(r.mean()),
            "faux_signaux": float((mfe <= 0).mean()),            # jamais en gain net, même un instant
            "qualite_entree_mfe_mediane": float(np.median(mfe)), "qualite_entree_mae_mediane": float(np.median(mae)),
            "benefices_rendus_moyens": float((mfe - net)[mfe > 0].mean()) if (mfe > 0).any() else 0.0,
            "rebond_apres_stop": (sum(x["rebond_apres_sortie"] for x in stops) / len(stops)) if stops else None,
            "duree_mediane_h": float(np.median([(x["ts_sortie"] - x["ts_entree"]) / H for x in liste])),
            "par_raison": pd.Series([x["raison"] for x in liste]).value_counts().to_dict(), **par_reg}


def evaluer(liste: list[dict[str, Any]], d: int, depuis: int | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for per, sel in (("calibration", [x for x in liste if x["ts_signal"] < d]),
                     ("validation", [x for x in liste if x["ts_signal"] >= d])):
        out[per] = {"statistiques": statistiques(sel), "notionnel": portefeuille(sel, "notionnel"),
                    "risque_comparable": portefeuille(sel, "risque")}
    if depuis is not None:
        sel = [x for x in liste if x["ts_signal"] >= depuis]
        out["prospectif"] = {"statistiques": statistiques(sel), "risque_comparable": portefeuille(sel, "risque")}
    return out


def achat_conservation(data: dict[str, pd.DataFrame], d: int, r: Regles) -> dict[str, Any]:
    """Panier équipondéré acheté à la première ouverture après D et revendu à la dernière clôture, coûts compris."""
    res = {}
    for m, df in data.items():
        v = df[df.index >= d]
        if len(v) < 2:
            continue
        co = r.demi_ecart + r.glissement
        brut = v["close"].iloc[-1] * (1 - co) * (1 - r.frais) / (v["open"].iloc[0] * (1 + co) * (1 + r.frais)) - 1
        eq = v["close"] / v["close"].iloc[0]
        res[m] = {"rendement_net": float(brut), "perte_maximale": float((1 - eq / eq.cummax()).max())}
    if not res:
        return {}
    panier = float(np.mean([x["rendement_net"] for x in res.values()]))
    return {"panier_equipondere": panier, "btc": res.get("BTC-EUR"), "par_marche": res}


def tendance_superieure(df: pd.DataFrame, pas: int) -> np.ndarray:
    """Confirmation multi-unités (approximation) : clôtures H4 et jour au-dessus de leur EMA 50 (bougies clôturées)."""
    idx = df.index.to_numpy(dtype=np.int64)
    ok = np.ones(len(df), bool)
    for tf in (4 * H, 24 * H):
        s = superieur(df, tf, pas)
        cc = s["close"].to_numpy(float)
        with np.errstate(invalid="ignore"):
            ok &= np.nan_to_num(vers_base(cc > ind.ema(cc, 50), s.index.to_numpy(dtype=np.int64), idx, pas)) > 0
    return ok


def chevauchement(a: np.ndarray, b: np.ndarray, tol: int) -> float | None:
    """Part des signaux de `a` ayant un signal de `b` à ± tol bougies."""
    ia, ib = np.flatnonzero(a), np.flatnonzero(b)
    if not len(ia):
        return None
    if not len(ib):
        return 0.0
    pos = np.searchsorted(ib, ia)
    proche = np.minimum(np.abs(ia - ib[np.clip(pos, 0, len(ib) - 1)]), np.abs(ia - ib[np.clip(pos - 1, 0, len(ib) - 1)]))
    return float((proche <= tol).mean())


def empreinte() -> str:
    return hashlib.sha256(MODULE.read_bytes()).hexdigest()


def main() -> int:  # noqa: C901,PLR0912,PLR0915 — protocole séquentiel, lisible d'un bloc
    ap = argparse.ArgumentParser()
    ap.add_argument("--markets", default=MARCHES)
    ap.add_argument("--root", default=os.environ.get("NELYQOR_MARKET_DATA", str(ROOT / "data" / "market")))
    ap.add_argument("--out", default="etude_patch20.json")
    ap.add_argument("--depuis", type=int, default=None, help="évaluation PROSPECTIVE : signaux postérieurs (ms)")
    ap.add_argument("--synthetique", action="store_true")
    a = ap.parse_args()
    t0 = time.time()
    mk = a.markets.split(",")
    if a.synthetique:
        d15, d1h = synthetique(mk[:4], Q, 12000), synthetique(mk[:4], H, 4000)
        flux_tr: dict[str, pd.DataFrame] = {}
    else:
        d15, d1h = charger(a.root, mk, "15m", 8000), charger(a.root, mk, "1h", 2000)
        flux_tr = charger_transactions(a.root, mk)
    if "BTC-EUR" not in d15 and d15:
        ref = next(iter(d15.values()))
    else:
        ref = d15.get("BTC-EUR")
    if ref is None:
        print("aucune donnée 15 min")
        return 1
    D = int(ref.index[int(len(ref) * 0.6)])
    reg_btc = regimes_btc(d1h.get("BTC-EUR"))
    atr15 = {m: ind.atr(*(df[k].to_numpy(float) for k in ("high", "low", "close"))) for m, df in d15.items()}
    atr1h = {m: ind.atr(*(df[k].to_numpy(float) for k in ("high", "low", "close"))) for m, df in d1h.items()}
    regp15 = {m: regime_marche(df, Q) for m, df in d15.items()}
    regp1h = {m: regime_marche(df, H) for m, df in d1h.items()}
    sup15 = {m: tendance_superieure(df, Q) for m, df in d15.items()}

    def lancer(nom: str, params: dict[str, Any], r: Regles, filtre: str | None = None,
               data: dict[str, pd.DataFrame] | None = None) -> list[dict[str, Any]]:
        res: list[dict[str, Any]] = []
        params = dict(params)
        sortie = params.pop("_sortie", None)
        if sortie:
            r = replace(r, sortie=sortie)
        for m, df in (data or d15).items():
            sig = pro.STRATEGIES_PRO[nom](params).signals(df)
            if filtre in ("regime", "regime_superieur"):
                sig = pro.filtrer_regime(sig, regp15[m], nom)
            if filtre == "regime_superieur":
                sig = pro.SignauxPro(sig.entry & sup15[m], sig.exit, sig.strength, sig.max_bars,
                                     getattr(sig, "stop", None))
            cyc = simuler(df, sig, r, atr_v=atr15[m], pas_ms=Q)
            res += enrichir(m, df, cyc, atr15[m], r, regp15[m], reg_btc, nom, Q)
        return res

    def score(liste: list[dict[str, Any]]) -> float:
        cal = [x for x in liste if x["ts_signal"] < D]
        return portefeuille(cal, "risque")["rendement_net"] if len(cal) >= 30 else -1.0

    def paires(params: dict[str, Any], r: Regles) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        longs, ls = [], []
        dispo = [m for m in PAIRES if m in d1h]
        for ma in dispo:
            for mb in dispo:
                if ma == mb:
                    continue
                st = pro.Paires(params, partenaire=d1h[mb])
                df = d1h[ma]
                cyc = simuler(df, st.signals(df), replace(r, stop_mode="atr", stop_atr=3.0), atr_v=atr1h[ma], pas_ms=H)
                for x in enrichir(ma, df, cyc, atr1h[ma], r, regp1h[ma], reg_btc, "paires", H):
                    longs.append({**x, "partenaire": mb})
                e = st.ecart
                pos = {int(t): k for k, t in enumerate(e.index.to_numpy(dtype=np.int64))}
                for x in cyc:
                    ie, js = pos.get(int(df.index[x["entree"]])), pos.get(int(df.index[x["sortie"]]))
                    if ie is not None and js is not None and np.isfinite(e["beta"].iloc[ie]):
                        ls.append({"marche": ma, "partenaire": mb, "ts_signal": int(df.index[x["signal"]]),
                                   "net_theorique": pro.paire_longue_courte(e, ie, js, r.frais,
                                                                            r.demi_ecart + r.glissement)})
        return longs, ls

    rapport: dict[str, Any] = {"version": "etude-patch20-1", "genere_ms": int(time.time() * 1000),
                               "source": ("SYNTHÉTIQUE — contrôle du programme, AUCUNE valeur probante" if a.synthetique
                                          else "RÉEL — API publique Bitvavo (bougies 15 min, 1 h, transactions)"),
                               "separation_calibration_validation": datetime.fromtimestamp(D / 1000, UTC).isoformat(),
                               "empreinte_module": empreinte(), "regles_execution": BASE.__dict__,
                               "selection_par_regime": pro.SELECTION, "protocole": __doc__}
    rapport["donnees"] = {u: {m: {"debut": datetime.fromtimestamp(df.index[0] / 1000, UTC).isoformat()[:16],
                                  "fin": datetime.fromtimestamp(df.index[-1] / 1000, UTC).isoformat()[:16],
                                  "bougies": len(df),
                                  "trous": int((np.diff(df.index.to_numpy(np.int64)) != p).sum())}
                              for m, df in dd.items()} for u, dd, p in (("15m", d15, Q), ("1h", d1h, H))}
    rapport["donnees"]["transactions"] = {
        m: {"transactions": len(t), "debut": datetime.fromtimestamp(int(t["timestamp"].min()) / 1000, UTC).isoformat()[:16],
            "fin": datetime.fromtimestamp(int(t["timestamp"].max()) / 1000, UTC).isoformat()[:16]}
        for m, t in flux_tr.items()}
    rapport["donnees"]["carnets_historiques"] = "aucun (non disponible publiquement) : non testé, jamais reconstitué"

    variantes: dict[str, list[dict[str, Any]]] = {}
    choix: dict[str, Any] = {}
    # 1. chaque stratégie SEULE : paramètres choisis sur la calibration
    for nom, grille in GRILLE.items():
        essais = []
        for prm in grille:
            liste = paires(prm, BASE)[0] if nom == "paires" else lancer(nom, prm, BASE)
            essais.append((score(liste), prm, liste))
        essais.sort(key=lambda z: z[0], reverse=True)
        choix[nom] = {"parametres": essais[0][1], "score_calibration": essais[0][0], "essais": len(grille),
                      "scores": [round(z[0], 4) for z in essais]}
        variantes[nom] = essais[0][2]
    rapport["parametres_regles_sur_calibration"] = choix
    # robustesse : conditions dégradées (paramètres déjà choisis, aucune nouvelle sélection)
    degr = BASE.degradees()
    for nom in GRILLE:
        if nom == "paires":
            variantes[f"{nom}__degrade"] = paires(choix[nom]["parametres"], degr)[0]
        else:
            variantes[f"{nom}__degrade"] = lancer(nom, choix[nom]["parametres"], degr)
    # 2. chaque stratégie dans SES régimes (sélection pré-enregistrée), puis combinaisons
    sel: list[dict[str, Any]] = []
    sup: list[dict[str, Any]] = []
    for nom in GRILLE:
        if nom == "paires":
            ok = [x for x in variantes[nom] if nom in pro.SELECTION.get(x["regime_pro"], ())]
        else:
            ok = lancer(nom, choix[nom]["parametres"], BASE, "regime")
            sup += [x for x in lancer(nom, choix[nom]["parametres"], BASE, "regime_superieur")]
        variantes[f"{nom}__regime"] = ok
        sel += ok
    variantes["COMBI_selection_par_regime"] = sel
    variantes["COMBI_toutes_simultanement"] = [x for nom in GRILLE for x in variantes[nom]]
    variantes["COMBI_selection_et_unites_superieures"] = sup
    # 3. flux réel (transactions) : profil de volume confirmé par delta/CVD/absorption, puis par les grosses transactions
    flux_data = {}
    for m, t in flux_tr.items():
        if m in d15:
            df = d15[m]
            f = pro.colonnes_flux(t, df.index.to_numpy(dtype=np.int64), Q)
            couvert = f["delta"].notna().to_numpy()
            if couvert.sum() >= 200:
                flux_data[m] = df.join(f)[couvert]
    if flux_data:
        for cle, prm in (("FLUX_profil_seul", {}), ("FLUX_profil_delta_cvd_absorption", {"flux": True}),
                         ("FLUX_profil_grosses_transactions", {"gros": True})):
            res = []
            for m, df in flux_data.items():
                sig = pro.VolumeProfile({**choix["volume_profile"]["parametres"], **prm}).signals(df)
                a_v = ind.atr(*(df[k].to_numpy(float) for k in ("high", "low", "close")))
                cyc = simuler(df, sig, BASE, atr_v=a_v, pas_ms=Q)
                res += enrichir(m, df, cyc, a_v, BASE, regime_marche(df, Q), reg_btc, "volume_profile", Q)
            variantes[cle] = res
    # 4. robot actuel (bougies 1 h, mêmes dates)
    a1: list[dict[str, Any]] = []
    for s in build_strategies(load_strategy_params()):
        for m, df in d1h.items():
            cyc = simuler(df, s.signals(df), replace(BASE, rejeter_stop_franchi=False, stop_mode="atr"),
                          atr_v=atr1h[m], pas_ms=H)
            a1 += [{**x, "strategie": s.name} for x in enrichir(m, df, cyc, atr1h[m], BASE, regp1h[m], reg_btc, s.name, H)]
    variantes["ROBOT_A1_tous_signaux"] = a1
    variantes["ROBOT_A2_filtre_moteur"] = filtre_moteur(a1)

    rapport["variantes"] = {k: evaluer(v, D, a.depuis) for k, v in variantes.items()}
    _, ls = paires(choix["paires"]["parametres"], BASE)
    nets = np.asarray([x["net_theorique"] for x in ls if x["ts_signal"] >= D])
    rapport["paires_longue_courte_THEORIQUE"] = {
        "avertissement": "NON EXÉCUTABLE au comptant (vente à découvert) ; coûts d'emprunt non modélisés",
        "trades_validation": int(len(nets)), "esperance_nette": float(nets.mean()) if len(nets) else None,
        "gagnants": float((nets > 0).mean()) if len(nets) else None}
    rapport["references"] = {"liquidites": {"rendement_net": 0.0, "perte_maximale": 0.0},
                             "achat_conservation": achat_conservation(d1h, D, BASE)}
    # doublons MESURÉS : part des signaux d'une nouvelle stratégie déjà émis (± tolérance) par une stratégie existante
    from backend.strategies.court_terme import CassureVolume, FausseCassure, RepliHaussier
    from backend.strategies.horizons import moyen_retour_moyenne_range

    def doublon(data: dict[str, pd.DataFrame], nouvelle: Any, existante: Any, tol: int) -> dict[str, Any]:
        z = []
        for df in data.values():
            x, y = nouvelle(df), existante(df)
            c1, c2 = chevauchement(x, y, tol), chevauchement(y, x, tol)
            if c1 is not None:
                z.append((int(x.sum()), int(y.sum()), c1, c2))
        n = sum(q[0] for q in z)
        return {"signaux_nouveaux": n, "signaux_existants": sum(q[1] for q in z),
                "part_nouveaux_deja_emis": float(np.average([q[2] for q in z], weights=[q[0] for q in z])) if n else None,
                "part_existants_repris": float(np.nanmean([q[3] for q in z if q[3] is not None])) if z else None}

    def p_(nom: str) -> Any:
        prm = {k: v for k, v in choix[nom]["parametres"].items() if not k.startswith("_")}
        return lambda df: pro.STRATEGIES_PRO[nom](prm).signals(df).entry

    rapport["doublons"] = {
        "liquidity_sweep_vs_fausse_cassure_15m": doublon(d15, p_("liquidity_sweep"),
                                                         lambda df: FausseCassure().signals(df).entry, 4),
        "break_retest_vs_cassure_volume_15m": doublon(d15, p_("break_retest"),
                                                      lambda df: CassureVolume().signals(df).entry, 16),
        "vwap_pullback_vs_repli_haussier_15m": doublon(d15, p_("vwap_pullback"),
                                                       lambda df: RepliHaussier().signals(df).entry, 4),
        "mean_reversion_pro_vs_mean_reversion_moteur_1h": doublon(
            d1h, p_("mean_reversion_pro"),
            lambda df: MeanReversion(load_strategy_params()["mean_reversion"]).signals(df).entry, 3),
        "mean_reversion_pro_vs_horizon_retour_moyenne_range_1h": doublon(
            d1h, p_("mean_reversion_pro"), lambda df: moyen_retour_moyenne_range(df).entry, 3),
        "bollinger_patch19": "stratégie OPPOSÉE (achat de la cassure de la bande HAUTE) : pas de doublon de signal"}
    rapport["limites"] = [
        "VWAP calculé sur les bougies (prix typique × volume), pas sur les transactions (non disponibles sur deux ans)",
        "carnets d'ordres : aucun historique public, déséquilibres non testés (seule une collecte prospective le "
        "permettra) ; flux et grosses transactions testés seulement sur la période de transactions collectée",
        "« grosses transactions » = transactions publiques ≥ 99,5e centile des montants des 7 jours précédents : "
        "approximation des baleines (aucune identité, aucun portefeuille) ; module de surveillance des baleines absent "
        "du dépôt : croisement non réalisé",
        "actualités et risques : aucun historique horodaté point-in-time vérifiable : non testés rétrospectivement",
        "confirmation multi-unités = H4 et jour > EMA 50, pas les 21 horizons du moteur d'essai",
        "A2 reproduit le filtre statistique du moteur, pas son classement, son dimensionnement ni ses filtres en direct",
        "écart et glissement fixes ; bougies 15 min : ordre intra-bougie inconnu (stop d'abord)",
        "perte maximale mesurée sur le capital réalisé"]
    rapport["duree_s"] = round(time.time() - t0, 1)
    Path(a.out).write_text(json.dumps(rapport, ensure_ascii=False, indent=1, default=str))
    print(resume(rapport))
    return 0


def _p(x: Any) -> str:
    return "—" if x is None else f"{x:+.2%}"


def resume(r: dict[str, Any]) -> str:
    li = [f"# Étude PATCH 20 — {r['source']}",
          f"Séparation calibration / validation : {r['separation_calibration_validation']} ; empreinte du module "
          f"{r['empreinte_module'][:16]}",
          f"Paramètres choisis sur la calibration : {json.dumps({k: v['parametres'] for k, v in r['parametres_regles_sur_calibration'].items()})}",
          "", "| Variante (VALIDATION) | Trades | Journées | ≥100 | Espérance nette | IC 90 % (journées) | t | Gagnants | "
          "Faux signaux | MFE / MAE médians | Risque comparable : rendement / perte max | Notionnel : rendement / perte max "
          "| Frais € | Rendus | Rebond après stop | Calibration : trades / espérance |",
          "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for k, v in r["variantes"].items():
        s, c = v["validation"]["statistiques"], v["calibration"]["statistiques"]
        rc, no = v["validation"]["risque_comparable"], v["validation"]["notionnel"]
        if not s.get("trades"):
            li.append(f"| {k} | 0 | — | — | — | — | — | — | — | — | — | — | — | — | — | {c.get('trades')} / "
                      f"{_p(c.get('esperance_nette'))} |")
            continue
        ic = s.get("ic90_bootstrap_journees")
        li.append(f"| {k} | {s['trades']} | {s['journees_independantes']} | "
                  f"{'oui' if s['occurrences_suffisantes'] else 'NON'} | {_p(s['esperance_nette'])} | "
                  f"{'—' if not ic else _p(ic[0]) + ' … ' + _p(ic[1])} | "
                  f"{'—' if s['t'] is None else format(s['t'], '.2f')} | {s['gagnants']:.0%} | {s['faux_signaux']:.0%} | "
                  f"{_p(s['qualite_entree_mfe_mediane'])} / {_p(s['qualite_entree_mae_mediane'])} | "
                  f"{_p(rc['rendement_net'])} / {_p(-rc['perte_maximale_realisee'])} | {_p(no['rendement_net'])} / "
                  f"{_p(-no['perte_maximale_realisee'])} | {rc['frais_et_couts_eur']} | {_p(s['benefices_rendus_moyens'])} | "
                  f"{'—' if s['rebond_apres_stop'] is None else format(s['rebond_apres_stop'], '.0%')} | "
                  f"{c.get('trades')} / {_p(c.get('esperance_nette'))} |")
    li += ["", "Par régime (validation, trades / espérance) :"]
    for k, v in r["variantes"].items():
        s = v["validation"]["statistiques"]
        if s.get("trades") and "__" not in k:
            rp = s.get("regime_pro", {})
            li.append(f"- {k} : " + " ; ".join(f"{g} {d['trades']} / {_p(d['esperance'])}" for g, d in rp.items()))
    pros = {k: v["prospectif"]["statistiques"] for k, v in r["variantes"].items() if "prospectif" in v}
    if pros:
        li += ["", "PROSPECTIF (signaux postérieurs au gel des règles) : " + "; ".join(
            f"{k} {s.get('trades', 0)} / {_p(s.get('esperance_nette'))}" for k, s in pros.items()
            if "__" not in k)]
    ac = r["references"]["achat_conservation"]
    li += ["", f"Références (validation) : liquidités +0,00 % ; achat-conservation panier "
           f"{_p(ac.get('panier_equipondere'))} ; BTC {_p((ac.get('btc') or {}).get('rendement_net'))} "
           f"(perte max BTC {_p(-((ac.get('btc') or {}).get('perte_maximale') or 0))})",
           f"Paires longue/courte THÉORIQUE (non exécutable) : {json.dumps(r['paires_longue_courte_THEORIQUE'], ensure_ascii=False)}",
           f"Doublons : {json.dumps(r['doublons'], ensure_ascii=False)}",
           "", "Données : " + json.dumps({u: {m: f"{d['debut']}→{d['fin']} ({d['bougies']}, trous {d['trous']})"
                                               for m, d in dd.items()} for u, dd in r["donnees"].items()
                                           if u in ("15m",)}, ensure_ascii=False),
           "Transactions : " + json.dumps(r["donnees"]["transactions"], ensure_ascii=False),
           "", "Limites : " + " ; ".join(r["limites"]), f"\nDurée {r['duree_s']} s"]
    return "\n".join(li)


if __name__ == "__main__":
    raise SystemExit(main())
