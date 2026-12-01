"""PATCH 15 (contre-expertise) — recherche financière : statistiques robustes, régimes, profils par crypto, familles
de stratégies issues de la littérature, apprentissage automatique en validation chronologique.

Principes (fixés AVANT les résultats) :
- l'unité statistique est le rendement JOURNALIER d'un portefeuille à capital limité (backend/research/portefeuille.py) :
  il intègre la dépendance entre positions simultanées et la corrélation entre cryptos (une même journée de baisse
  touche toutes les positions) — au lieu de traiter chaque position comme indépendante ;
- incertitude : bootstrap STATIONNAIRE (Politis & Romano, 1994) sur les jours, blocs de longueur moyenne 10 jours ;
- tests répétés : ratio de Sharpe DÉGONFLÉ (Bailey & López de Prado, 2014) avec le nombre CUMULÉ d'essais de toutes
  les études (registre docs/research/registre_essais.json) et « Reality Check » de White (2000) contre les euros ;
- validation chronologique successive (walk-forward, 5 plis) pour toute sélection ou tout modèle appris ;
- les périodes déjà examinées par une étude précédente sont déclarées « consultées » : elles ne sont plus jamais
  présentées comme inédites. La seule validation réellement inédite est PROSPECTIVE (données postérieures à l'étude).
Aucune bougie inventée ; les trous sont comptés et laissés vides.
"""
from __future__ import annotations

import math
from collections.abc import Callable
from statistics import NormalDist
from typing import Any

import numpy as np
import pandas as pd

from ..features.indicators import adx, atr, ema, rsi, sma
from ..strategies.base import Signals

J_MS = 86_400_000
EULER = 0.5772156649015329


# ------------------------------------------------------------------------------------------------ qualité des données
def verifier(df: pd.DataFrame, pas_ms: int) -> dict[str, Any]:
    """Horodatages en millisecondes, croissants, alignés sur l'unité ; trous et doublons comptés (jamais comblés)."""
    t = df.index.to_numpy(dtype="int64")
    if len(t) < 2:
        return {"ok": False, "raison": "historique vide"}
    d = np.diff(t)
    unite_ms = 1e11 < t[0] < 1e13             # ms depuis 1970 (entre 1973 et 2286) : ni secondes, ni microsecondes
    return {"ok": bool(unite_ms and (d > 0).all() and (t % pas_ms == 0).all()), "unite_ms": bool(unite_ms),
            "croissant": bool((d > 0).all()), "aligne": bool((t % pas_ms == 0).all()),
            "trous": int((d > pas_ms).sum()), "bougies_manquantes": int(((d // pas_ms) - 1).clip(min=0).sum()),
            "nan": int(df[["open", "high", "low", "close"]].isna().any(axis=1).sum()),
            "debut_ms": int(t[0]), "fin_ms": int(t[-1])}


# -------------------------------------------------------------------------------------------- statistiques robustes
def _indices(n: int, p: float, rng: np.random.Generator) -> np.ndarray:
    """Indices d'un tirage du bootstrap stationnaire (vectorisé) : un nouveau bloc commence avec la probabilité p."""
    nouveau = rng.random(n) < p
    nouveau[0] = True
    bloc = np.cumsum(nouveau) - 1
    debuts = rng.integers(n, size=int(bloc[-1]) + 1)
    premier = np.flatnonzero(nouveau)
    return (debuts[bloc] + (np.arange(n) - premier[bloc])) % n


def bootstrap_stationnaire(x: np.ndarray, bloc_moyen: float = 10.0, tirages: int = 2000, graine: int = 11
                           ) -> np.ndarray:
    """Moyennes rééchantillonnées par blocs de longueur géométrique (Politis & Romano, 1994)."""
    x = np.asarray(x, dtype=float)
    n = len(x)
    rng = np.random.default_rng(graine)
    p = 1.0 / bloc_moyen
    return np.array([x[_indices(n, p, rng)].mean() for _ in range(tirages)])


def sharpe_deflate(r: np.ndarray, n_essais: int, var_sharpe_essais: float | None = None) -> dict[str, Any]:
    """Probabilité que le vrai Sharpe (journalier) dépasse celui qu'on attendrait du MEILLEUR de `n_essais` essais sans
    avantage (Bailey & López de Prado, 2014), corrigée de l'asymétrie et de l'aplatissement."""
    r = np.asarray(r, dtype=float)
    n = len(r)
    if n < 30 or np.std(r) == 0:
        return {"sharpe_jour": None, "dsr": None, "note": "trop peu de jours"}
    sr = float(np.mean(r) / np.std(r, ddof=1))
    g3 = float(pd.Series(r).skew())
    g4 = float(pd.Series(r).kurt()) + 3
    v = var_sharpe_essais if var_sharpe_essais is not None else 1.0 / n
    nd = NormalDist()
    m = max(1, n_essais)
    sr0 = math.sqrt(v) * ((1 - EULER) * nd.inv_cdf(1 - 1 / m) + EULER * nd.inv_cdf(1 - 1 / (m * math.e))) if m > 1 else 0.0
    den = math.sqrt(max(1e-12, 1 - g3 * sr + (g4 - 1) / 4 * sr * sr))
    z = (sr - sr0) * math.sqrt(n - 1) / den
    return {"sharpe_jour": sr, "sharpe_annuel": sr * math.sqrt(365), "seuil_sharpe_jour": sr0, "dsr": nd.cdf(z),
            "essais": m, "jours": n}


def reality_check(rendements: dict[str, np.ndarray], tirages: int = 1000, bloc_moyen: float = 10.0,
                  graine: int = 5) -> dict[str, Any]:
    """Reality Check de White (2000) : H0 « aucune stratégie ne bat les euros (0 %) » ; p-valeur du MEILLEUR rendement
    moyen journalier parmi toutes les stratégies examinées, par bootstrap stationnaire commun (mêmes jours tirés)."""
    noms = [k for k, v in rendements.items() if len(v)]
    if not noms:
        return {"p_valeur": None}
    T = min(len(rendements[k]) for k in noms)
    X = np.column_stack([np.asarray(rendements[k][-T:], float) for k in noms])
    stat = math.sqrt(T) * X.mean(axis=0).max()
    rng = np.random.default_rng(graine)
    p = 1.0 / bloc_moyen
    centre = X - X.mean(axis=0)
    cpt = 0
    for _ in range(tirages):
        if math.sqrt(T) * centre[_indices(T, p, rng)].mean(axis=0).max() >= stat:
            cpt += 1
    meilleure = noms[int(np.argmax(X.mean(axis=0)))]
    return {"p_valeur": cpt / tirages, "meilleure": meilleure, "strategies": len(noms), "jours": T}


def jours(valeur: pd.Series) -> np.ndarray:
    """Rendements journaliers d'une série de valeur de portefeuille (horodatage ms)."""
    if valeur is None or len(valeur) < 2:
        return np.array([])
    s = pd.Series(valeur.to_numpy(float), index=pd.to_datetime(valeur.index, unit="ms", utc=True))
    d = s.resample("1D").last().dropna()
    return d.pct_change().dropna().to_numpy(float)


# ---------------------------------------------------------------------------------------------------- régimes
REGIMES = ("fortement_haussier", "moderement_haussier", "baissier", "lateral", "accumulation", "distribution",
           "retournement_potentiel", "forte_volatilite", "faible_liquidite", "indetermine")


def regimes(df: pd.DataFrame) -> np.ndarray:
    """Régime CAUSAL par bougie journalière (définitions fixées a priori, priorité dans l'ordre ci-dessous)."""
    c, h, lo, v = (df[k].to_numpy(float) for k in ("close", "high", "low", "volume"))
    n = len(c)
    out = np.full(n, "indetermine", dtype=object)
    with np.errstate(invalid="ignore", divide="ignore"):
        r30 = c / np.roll(c, 30) - 1
        r30[:30] = np.nan
        s50, s200 = sma(c, 50), sma(c, 200)
        lr = np.diff(np.log(c), prepend=np.nan)
        vol = pd.Series(lr).rolling(20, min_periods=20).std().to_numpy()
        vq90 = pd.Series(vol).shift(1).rolling(365, min_periods=120).quantile(0.9).to_numpy()
        vq25 = pd.Series(vol).shift(1).rolling(365, min_periods=120).quantile(0.25).to_numpy()
        eur = pd.Series(v * c).rolling(30, min_periods=10).median().to_numpy()
        eq10 = pd.Series(eur).shift(1).rolling(365, min_periods=120).quantile(0.1).to_numpy()
        a = adx(h, lo, c, 14)
        pos = (c - pd.Series(lo).rolling(60, min_periods=60).min().to_numpy()) / \
              (pd.Series(h).rolling(60, min_periods=60).max().to_numpy() - pd.Series(lo).rolling(60, min_periods=60).min().to_numpy())
        vtend = sma(v, 10) / sma(v, 60)
        sous = pd.Series(c < s50).rolling(40, min_periods=40).sum().shift(1).to_numpy()
        regles: list[tuple[str, np.ndarray]] = [
            ("faible_liquidite", eur < eq10),
            ("forte_volatilite", vol > vq90),
            ("retournement_potentiel", (sous >= 30) & (c > s50)),
            ("accumulation", (vol < vq25) & (pos < 0.5) & (vtend > 1.1)),
            ("distribution", (pos > 0.8) & (vtend > 1.2) & (np.abs(r30) < 0.05)),
            ("fortement_haussier", (r30 > 0.20) & (c > s50) & (s50 > s200)),
            ("moderement_haussier", (r30 > 0.03) & (c > s50)),
            ("baissier", (r30 < -0.05) & (c < s50)),
            ("lateral", (np.abs(r30) <= 0.05) & (a < 20)),
        ]
    for nom, m in reversed(regles):          # la première règle de la liste a la priorité
        out[np.nan_to_num(m.astype(float), nan=0).astype(bool)] = nom
    return out


# ------------------------------------------------------------------------------------------- profil par crypto
def profil(df: pd.DataFrame, btc: pd.DataFrame | None) -> dict[str, Any]:
    """Profil statistique individuel (bougies journalières), mesuré seulement sur les données disponibles."""
    c, h, lo, v = (df[k].to_numpy(float) for k in ("close", "high", "low", "volume"))
    lr = pd.Series(np.log(c)).diff()
    r = pd.Series(c).pct_change()
    fwd5 = pd.Series(c).shift(-5) / pd.Series(c) - 1
    up, dn = r > 0.10, r < -0.10
    s20 = sma(c, 20)
    signe = np.sign(pd.Series(s20).diff().to_numpy())
    runs, cur = [], 0
    for k in range(1, len(signe)):
        if signe[k] == signe[k - 1] and signe[k] != 0:
            cur += 1
        else:
            if cur:
                runs.append(cur)
            cur = 1
    hh20 = pd.Series(h).rolling(20).max().shift(1).to_numpy()
    with np.errstate(invalid="ignore"):
        casse = c > hh20
        fausse = [bool(np.any(c[k + 1:k + 4] < hh20[k])) for k in np.flatnonzero(casse) if k + 4 < len(c)]
        ll20 = pd.Series(lo).rolling(20).min().shift(1).to_numpy()
        touche = np.flatnonzero(lo <= ll20 * 1.01)
        rebond = [bool(c[k + 3] > c[k] * 1.03) for k in touche if k + 3 < len(c)]
    out: dict[str, Any] = {
        "jours": int(len(c)), "volatilite_annuelle": float(lr.std() * math.sqrt(365)),
        "amplitude_moyenne_jour": float(np.nanmean((h - lo) / c)),
        "duree_moyenne_tendance_j": float(np.mean(runs)) if runs else None,
        "apres_hausse_10pc_5j": float(fwd5[up].mean()) if up.any() else None, "n_hausses_10pc": int(up.sum()),
        "apres_baisse_10pc_5j": float(fwd5[dn].mean()) if dn.any() else None, "n_baisses_10pc": int(dn.sum()),
        "frequence_rebond_support": float(np.mean(rebond)) if rebond else None,
        "frequence_fausse_cassure": float(np.mean(fausse)) if fausse else None,
        "volume_median_eur_30j": float(pd.Series(v * c).tail(30).median()),
        "note": "écart et coûts d'exécution historiques non disponibles en bougies : mesurés en direct par le moteur",
    }
    if btc is not None and len(btc):
        rb = btc["close"].pct_change()
        j = pd.concat([r.set_axis(df.index), rb], axis=1, join="inner").dropna()
        if len(j) > 60:
            cv = np.cov(j.iloc[:, 0], j.iloc[:, 1])
            out["beta_btc"] = float(cv[0, 1] / cv[1, 1])
            out["correlation_btc"] = float(np.corrcoef(j.iloc[:, 0], j.iloc[:, 1])[0, 1])
    return out


# ----------------------------------------------------------------------------------- nouvelles familles (journalier)
def tsmom(jours_mom: int = 28, filtre_sma: int = 50) -> Callable[[pd.DataFrame], Signals]:
    """Momentum TEMPOREL (Liu & Tsyvinski, 2021) : achat si le rendement des `jours_mom` derniers jours est positif et
    la clôture au-dessus de la moyenne `filtre_sma` ; sortie quand le rendement redevient négatif."""
    def f(df: pd.DataFrame) -> Signals:
        c = df["close"].to_numpy(float)
        with np.errstate(invalid="ignore"):
            r = c / np.roll(c, jours_mom) - 1
            r[:jours_mom] = np.nan
            entry = (r > 0) & (c > sma(c, filtre_sma))
            exit_ = r < 0
        return Signals(np.nan_to_num(entry.astype(float)).astype(bool), np.nan_to_num(exit_.astype(float)).astype(bool),
                       np.clip(np.nan_to_num(r), 0, 1), 60)
    return f


def conditionnel_btc(f: Callable[[pd.DataFrame], Signals], btc: pd.DataFrame, sma_j: int = 100
                     ) -> Callable[[pd.DataFrame], Signals]:
    """Entrées autorisées seulement si Bitcoin clôturait au-dessus de sa moyenne `sma_j` jours à la DERNIÈRE journée
    COMPLÈTE (décalage d'un jour : aucune information future)."""
    b = btc["close"].astype(float)
    ok = (b > b.rolling(sma_j, min_periods=sma_j).mean()).astype(float)
    ok_j = pd.Series(ok.to_numpy(), index=(btc.index.astype("int64") // J_MS) + 1)   # disponible le lendemain

    def g(df: pd.DataFrame) -> Signals:
        s = f(df)
        jours_df = df.index.astype("int64") // J_MS
        m = ok_j.reindex(jours_df).fillna(0).to_numpy(bool)
        return Signals(s.entry & m, s.exit, s.strength, s.max_bars)
    return g


def rotation(data: dict[str, pd.DataFrame], btc: pd.DataFrame | None, top: int = 3, jours_mom: int = 28,
             saut: int = 1, frequence: int = 7, filtre_btc: bool = True, capital: float = 100.0,
             frais: float = 0.0025, cout_ordre: float = 0.0015, min_ordre: float = 5.0,
             debut: int | None = None, min_volume_eur: float = 50_000.0) -> dict[str, Any]:
    """Momentum TRANSVERSAL / rotation (Liu, Tsyvinski & Wu, 2022) : tous les `frequence` jours, détenir à parts égales
    les `top` cryptos au meilleur rendement sur `jours_mom` jours (en sautant le dernier jour), parmi celles dont le
    volume médian 30 j (point dans le temps) dépasse `min_volume_eur`. Filtre facultatif : rien si BTC < SMA 100.
    Comptabilité réelle : frais, écart + glissement, minimum d'ordre, seules les différences sont échangées."""
    idx = sorted(set().union(*(set(d.index.astype("int64")) for d in data.values())))
    T = pd.Index(idx)
    C = pd.DataFrame({m: d["close"].reindex(T) for m, d in data.items()})
    OUV = pd.DataFrame({m: d["open"].reindex(T) for m, d in data.items()})
    V = pd.DataFrame({m: (d["volume"] * d["close"]).reindex(T) for m, d in data.items()})
    mom = C.shift(saut) / C.shift(saut + jours_mom) - 1
    liq = V.rolling(30, min_periods=10).median()
    btc_ok = None
    if filtre_btc and btc is not None:
        b = btc["close"].reindex(T)
        btc_ok = (b > b.rolling(100, min_periods=100).mean()).to_numpy()
    cash, qte = capital, {m: 0.0 for m in data}
    valeur, frais_tot, echanges = [], 0.0, 0
    k0 = int(np.searchsorted(T.to_numpy(), debut)) if debut is not None else 0
    for k in range(len(T)):
        px_o = OUV.iloc[k]
        if k >= k0 and k >= jours_mom + saut + 1 and (k - k0) % frequence == 0:
            # décision avec les CLÔTURES de k−1 (connues), exécution à l'OUVERTURE de k
            m_prev, l_prev = mom.iloc[k - 1], liq.iloc[k - 1]
            elig = [m for m in data if np.isfinite(m_prev[m]) and np.isfinite(px_o[m]) and l_prev[m] >= min_volume_eur]
            cible = [] if (btc_ok is not None and not bool(btc_ok[k - 1])) else \
                sorted(elig, key=lambda m: -m_prev[m])[:top]
            cible = [m for m in cible if m_prev[m] > 0]           # jamais acheter un momentum négatif
            val = cash + sum(qte[m] * float(np.nan_to_num(px_o[m])) for m in data)
            poids = {m: (1.0 / top if m in cible else 0.0) for m in data}
            for m in sorted(data, key=lambda x: poids[x]):        # ventes d'abord (libèrent les espèces)
                px = float(px_o[m])
                if not np.isfinite(px):
                    continue
                delta = poids[m] * val - qte[m] * px
                if abs(delta) < min_ordre:
                    continue
                if delta < 0:
                    q = min(qte[m], -delta / px)
                    brut = q * px * (1 - cout_ordre)
                    cash += brut * (1 - frais)
                    frais_tot += brut * frais
                    qte[m] -= q
                else:
                    montant = min(delta, cash)
                    if montant < min_ordre:
                        continue
                    q = montant / (px * (1 + cout_ordre) * (1 + frais))
                    frais_tot += montant - q * px * (1 + cout_ordre)
                    cash -= montant
                    qte[m] += q
                echanges += 1
        cl = C.iloc[k]
        valeur.append(cash + sum(qte[m] * float(np.nan_to_num(cl[m])) for m in data))
    serie = pd.Series(valeur, index=T)
    fin = cash + sum(qte[m] * float(np.nan_to_num(C.iloc[-1][m])) * (1 - cout_ordre) * (1 - frais) for m in data)
    pic = np.maximum.accumulate(serie.to_numpy()[k0:]) if len(serie) > k0 else np.array([capital])
    return {"valeur": serie.iloc[k0:], "valeur_finale": fin, "rendement": fin / capital - 1, "frais_eur": frais_tot,
            "echanges": echanges, "baisse_max": float(np.min(serie.to_numpy()[k0:] / pic - 1)) if len(pic) else 0.0}


# ------------------------------------------------------------------------- apprentissage automatique (chronologique)
def caracteristiques(df: pd.DataFrame, btc: pd.DataFrame | None) -> pd.DataFrame:
    c, h, lo, v = (df[k].to_numpy(float) for k in ("close", "high", "low", "volume"))
    X = pd.DataFrame(index=df.index)
    for k in (1, 5, 10, 20, 60):
        X[f"r{k}"] = pd.Series(c).pct_change(k).to_numpy()
    lr = pd.Series(np.log(c)).diff()
    X["vol20"] = lr.rolling(20).std().to_numpy()
    X["vol_ratio"] = (lr.rolling(5).std() / lr.rolling(60).std()).to_numpy()
    X["rsi"] = rsi(c, 14)
    X["adx"] = adx(h, lo, c, 14)
    X["dist_sma50"] = c / sma(c, 50) - 1
    X["dist_ema200"] = c / ema(c, 200) - 1
    X["vol_rel"] = (pd.Series(v).rolling(5).mean() / pd.Series(v).rolling(60).mean()).to_numpy()
    X["atr_rel"] = atr(h, lo, c) / c
    if btc is not None:
        b = btc["close"].reindex(df.index).ffill()
        X["btc_r20"] = b.pct_change(20).to_numpy()
        X["btc_sma100"] = (b / b.rolling(100).mean() - 1).to_numpy()
    return X


def signaux_ml(df: pd.DataFrame, btc: pd.DataFrame | None, modele: str, horizon: int = 10, cout: float = 0.008,
               seuil: float = 0.55, plis: int = 5, min_apprentissage: int = 365) -> tuple[Signals, dict[str, Any]]:
    """Signal d'achat = probabilité prédite que le rendement exécutable à `horizon` jours dépasse le coût. Modèle
    réentraîné au début de chaque pli sur les SEULES données dont la cible était connue (purge de `horizon` jours) ;
    seuil fixé a priori. Aucune donnée future, aucun mélange chronologique."""
    from sklearn.ensemble import GradientBoostingClassifier, RandomForestClassifier
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler
    from sklearn.tree import DecisionTreeClassifier

    X = caracteristiques(df, btc)
    o, c = df["open"].to_numpy(float), df["close"].to_numpy(float)
    fwd = pd.Series(c).shift(-horizon).to_numpy() / pd.Series(o).shift(-1).to_numpy() - 1
    y = (fwd > cout).astype(float)
    y[~np.isfinite(fwd)] = np.nan
    n = len(df)
    proba = np.full(n, np.nan)
    bornes = np.linspace(min_apprentissage, n, plis + 1).astype(int)
    fabrique = {
        "logistique": lambda: make_pipeline(StandardScaler(), LogisticRegression(C=0.1, max_iter=500)),
        "arbre": lambda: DecisionTreeClassifier(max_depth=3, min_samples_leaf=50, random_state=0),
        "foret": lambda: RandomForestClassifier(n_estimators=100, max_depth=4, min_samples_leaf=50, random_state=0,
                                                n_jobs=1),
        "gradient_boosting": lambda: GradientBoostingClassifier(n_estimators=100, max_depth=2, learning_rate=0.05,
                                                                subsample=0.8, random_state=0),
    }
    briers: list[float] = []
    for a, b in zip(bornes[:-1], bornes[1:], strict=True):
        fin_app = a - horizon - 1                                  # purge : cibles connues avant le pli
        mask = np.zeros(n, bool)
        mask[:max(0, fin_app)] = True
        mask &= np.isfinite(y) & X.notna().all(axis=1).to_numpy()
        if mask.sum() < 200 or len(set(y[mask])) < 2:
            continue
        mdl = fabrique[modele]()
        mdl.fit(X.to_numpy()[mask], y[mask])
        test = np.arange(a, b)
        ok = X.iloc[test].notna().all(axis=1).to_numpy()
        p = np.full(len(test), np.nan)
        if ok.any():
            p[ok] = mdl.predict_proba(X.to_numpy()[test[ok]])[:, 1]
        proba[test] = p
        yt = y[test]
        f = np.isfinite(p) & np.isfinite(yt)
        if f.any():
            briers.append(float(np.mean((p[f] - yt[f]) ** 2)))
    entry = np.nan_to_num(proba) > seuil
    exit_ = np.nan_to_num(proba, nan=1.0) < 0.5
    base = float(np.nanmean(y))
    return (Signals(entry, exit_, np.nan_to_num(proba), horizon),
            {"brier_moyen": float(np.mean(briers)) if briers else None, "brier_reference": base * (1 - base),
             "plis": len(briers), "taux_de_base": base})
