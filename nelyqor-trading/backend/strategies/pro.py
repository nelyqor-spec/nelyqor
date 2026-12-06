"""PATCH 20 — stratégies « professionnelles » EXPÉRIMENTALES (laboratoire seulement, achat au comptant).

DÉSACTIVÉES PAR DÉFAUT (`ACTIVES_PAR_DEFAUT = False`) : aucune n'est ajoutée à `build_strategies`, aucune n'est lue par
le moteur. Leur usage en simulation demanderait une validation puis l'autorisation explicite du propriétaire.

Règles communes (identiques à `cycle.simuler`, la fonction d'estimation du moteur) :
- tout est calculé à la CLÔTURE de la bougie t avec les bougies ≤ t ; l'exécution a lieu à l'OUVERTURE de t + 1 ;
- les niveaux d'unité supérieure (H1, H4, jour) ne sont connus qu'à la clôture de leur dernière sous-bougie ;
- `stop` (tableau) = niveau STRUCTUREL connu à la clôture du signal, utilisé avec `Regles(stop_mode="signal")` et borné
  par `cycle.stop_depart` (0,5 à 5 ATR sous la clôture) ; il n'est jamais redescendu ;
- une valeur manquante (trou de données) donne FAUX : aucun signal n'est produit sur une donnée absente ;
- aucune vente à découvert n'est exécutée : la variante « paire longue/courte » est THÉORIQUE (`paire_longue_courte`)
  et marquée non exécutable au comptant.

Conditions (paramètres = HYPOTHÈSES de départ, non validées) :
1. break_retest — résistance = plus haut des `n_niveau` dernières bougies d'unité `tf_niveau` (H1/H4/jour) CLÔTURÉES ;
   cassure confirmée = deux clôtures de base au-dessus de la résistance (+ volume relatif ≥ `vol_min`) ; retest dans les
   `fenetre` bougies suivantes : plus bas ≤ résistance + 0,25 ATR, clôture > résistance, bougie haussière avec mèche
   basse (clôture dans la moitié haute) = REJET → entrée. Stop : min(plus bas du retest, résistance) − 0,25 ATR.
   Invalidation : clôture < résistance − 0,5 ATR. Annulation avant entrée : clôture sous la résistance − 0,25 ATR.
2. liquidity_sweep — creux de référence = plus bas des bougies [t − `n_creux`, t − 3] ; balayage : plus bas < creux puis
   clôture > creux (réintégration, même bougie ou suivante) ; confirmation du changement de structure : clôture > plus
   haut des 6 bougies précédant le balayage, dans les `fenetre` bougies. Stop / invalidation : plus bas du balayage
   − 0,25 ATR ; sortie si deux clôtures sous le creux réintégré.
3. vwap_pullback — VWAP ancré sur la journée UTC (prix typique × volume des bougies : approximation, le VWAP des
   transactions n'est pas disponible sur deux ans) ; tendance : EMA 50 > EMA 200 en H1 clôturé et clôture > VWAP sur
   ≥ 70 % des 16 dernières bougies ; repli contrôlé : plus bas des 4 dernières bougies ≤ VWAP + 0,25 ATR sans clôture
   < VWAP − 0,5 ATR ; reprise : clôture > plus haut précédent, volume relatif ≥ `vol_min`, clôture > VWAP. Stop :
   plus bas du repli − 0,25 ATR. Sortie : deux clôtures sous le VWAP.
4. opening_range — plages d'ouverture Asie (09:00 Tokyo), Europe (08:00 Londres) et États-Unis (09:30 New York),
   converties en UTC JOUR PAR JOUR avec les changements d'heure (zoneinfo) ; plage = `minutes_plage` premières minutes ;
   compression : largeur ≤ médiane des 20 plages précédentes de la même séance ; cassure : première clôture > haut de
   plage dans les `fenetre_h` heures, volume relatif ≥ `vol_min`. Stop : bas de plage. Sortie : clôture < milieu de plage.
5. volume_profile — profil de volume glissant (`n_profil` bougies, volume de chaque bougie réparti uniformément sur son
   intervalle de prix, 40 classes) : POC, zone de valeur 70 % (VAL–VAH), HVN/LVN ; entrée : REJET de la VAL (plus bas
   ≤ VAL, clôture > VAL, bougie haussière). Variante FLUX (`flux=True`, seulement si les colonnes issues des
   TRANSACTIONS réelles Bitvavo sont présentes) : delta acheteur − vendeur > 0, CVD montant sur 4 bougies, ABSORPTION
   (volume vendeur ≥ 1,5 × sa moyenne sans nouveau plus bas en clôture). Le carnet d'ordres n'a PAS d'historique : le
   déséquilibre du carnet n'est pas testable rétrospectivement (jamais reconstitué). Stop : plus bas − 0,25 ATR.
   Sortie : clôture ≥ POC (thèse atteinte) ou deux clôtures sous VAL − 0,5 ATR.
6. mean_reversion_pro — marché en range préalablement identifié : ADX H1 < 20, largeur de Bollinger entre ses 20e et
   80e centiles, pente de l'EMA 50 sur 24 bougies < 1 ATR ; excès : clôture < bande basse de Bollinger (20, 2) ET
   < bande basse de Keltner (EMA 20 − 1,5 ATR) ET RSI 14 < 30 ; confirmation : clôture suivante en hausse. Stop : plus
   bas des 3 dernières bougies − 0,5 ATR. Sortie : clôture ≥ SMA 20 ; PROTECTION TENDANCE : sortie si ADX H1 > 30.
   Doublon partiel avec `MeanReversion` (z-score + ADX + régime latéral) — mesuré par l'étude ; opposé à la cassure
   Bollinger du patch 19 (achat de la cassure HAUTE).
7. momentum_squeeze — compression : Bollinger (20, 2) à l'intérieur de Keltner (EMA 20 ± 1,5 ATR) pendant ≥ 6 bougies ;
   expansion : sortie de compression, puis dans les 3 bougies clôture > plus haut de la compression, > SMA 20 et volume
   relatif ≥ `vol_min`. Stop : plus bas de la compression − 0,25 ATR. Sortie dynamique : clôture < EMA 20 (le suiveur
   de volatilité de `cycle.Regles` est comparé par l'étude).
8. paires — valeur relative A/B (bougies 1 h) : β et α par régression de log A sur log B sur `fenetre` heures
   PASSÉES, réestimés toutes les 24 h ; écart z ; cointégration : statistique ADF (sans retard) du résidu ≤ −3,0 ;
   corrélation des rendements 7 jours ≥ 0,6. Entrée (A seulement, au comptant) : z < −`z_entree`. Sortie : z > −0,5, ou
   RUPTURE (corrélation < 0,4, cointégration perdue, z < −4).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from ..features import indicators as ind
from ..models.regime_pro import HEURE_MS, pas_base, superieur, vers_base
from .base import Signals, Strategy

ACTIVES_PAR_DEFAUT = False
JOUR_MS = 24 * HEURE_MS


@dataclass
class SignauxPro(Signals):
    """Signaux + stop STRUCTUREL connu à la clôture du signal (NaN = stop ATR par défaut)."""

    stop: np.ndarray | None = None


def _base(df: pd.DataFrame) -> tuple[np.ndarray, ...]:
    return tuple(df[k].to_numpy(dtype=float) for k in ("open", "high", "low", "close", "volume"))


def _bool(x: np.ndarray) -> np.ndarray:
    return np.nan_to_num(np.asarray(x, dtype=float), nan=0.0).astype(bool)


def _ctx(df: pd.DataFrame) -> tuple[int, np.ndarray, np.ndarray]:
    pas = pas_base(df)
    o, h, lo, c, v = _base(df)
    return pas, df.index.to_numpy(dtype=np.int64), ind.atr(h, lo, c)


def _ema_h1(df: pd.DataFrame, pas: int, idx: np.ndarray, n: int) -> np.ndarray:
    h1 = superieur(df, HEURE_MS, pas)
    return vers_base(ind.ema(h1["close"].to_numpy(dtype=float), n), h1.index.to_numpy(dtype=np.int64), idx, pas)


def _adx_h1(df: pd.DataFrame, pas: int, idx: np.ndarray) -> np.ndarray:
    h1 = superieur(df, HEURE_MS, pas)
    a = ind.adx(*(h1[k].to_numpy(dtype=float) for k in ("high", "low", "close")))
    return vers_base(a, h1.index.to_numpy(dtype=np.int64), idx, pas)


class _Pro(Strategy):
    DEFAUTS: dict[str, Any] = {}

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        super().__init__({**self.DEFAUTS, **(params or {})})


class BreakRetest(_Pro):
    name = "break_retest"
    DEFAUTS = {"tf_niveau": 4 * HEURE_MS, "n_niveau": 20, "vol_min": 1.2, "fenetre": 24, "max_heures": 24}

    def signals(self, df: pd.DataFrame) -> SignauxPro:
        pas, idx, a = _ctx(df)
        o, h, lo, c, v = _base(df)
        sup = superieur(df, int(self.p["tf_niveau"]), pas)
        res = pd.Series(sup["high"].to_numpy(float)).rolling(int(self.p["n_niveau"]),
                                                              min_periods=int(self.p["n_niveau"])).max().to_numpy()
        R = vers_base(res, sup.index.to_numpy(dtype=np.int64), idx, pas)
        rv = ind.rel_volume(v, 20)
        n = len(c)
        entry, exit_, stop = np.zeros(n, bool), np.zeros(n, bool), np.full(n, np.nan)
        niveau_actif = np.full(n, np.nan)
        etat, L, t_conf = 0, np.nan, -1       # 0 : attente ; 1 : cassure vue ; 2 : confirmée, attente du retest
        for t in range(1, n):
            if not (a[t] == a[t] and R[t] == R[t] and c[t] == c[t]):
                etat = 0
                continue
            if etat == 0:
                if c[t] > R[t] * 1.001 and c[t - 1] <= R[t] and rv[t] >= float(self.p["vol_min"]):
                    etat, L = 1, R[t]
            elif etat == 1:
                etat, t_conf = (2, t) if c[t] > L else (0, -1)
            elif etat == 2:
                if t - t_conf > int(self.p["fenetre"]) or c[t] < L - 0.25 * a[t]:
                    etat = 0
                elif (lo[t] <= L + 0.25 * a[t] and c[t] > L and c[t] > o[t] and h[t] > lo[t]
                      and (c[t] - lo[t]) >= 0.5 * (h[t] - lo[t])):
                    entry[t], stop[t], niveau_actif[t] = True, min(lo[t], L) - 0.25 * a[t], L
                    etat = 0
        niv = pd.Series(niveau_actif).ffill().to_numpy()
        with np.errstate(invalid="ignore"):
            exit_ = _bool(c < niv - 0.5 * a)
        return SignauxPro(entry, exit_, np.full(n, 0.5), max(1, int(self.p["max_heures"] * HEURE_MS // pas)), stop)


class LiquiditySweep(_Pro):
    name = "liquidity_sweep"
    DEFAUTS = {"n_creux": 48, "fenetre": 12, "max_heures": 16}

    def signals(self, df: pd.DataFrame) -> SignauxPro:
        pas, idx, a = _ctx(df)
        o, h, lo, c, v = _base(df)
        nc = int(self.p["n_creux"])
        creux = pd.Series(lo).rolling(nc - 2, min_periods=nc - 2).min().shift(3).to_numpy()
        n = len(c)
        entry, stop = np.zeros(n, bool), np.full(n, np.nan)
        niveau = np.full(n, np.nan)
        etat, S, bas_sweep, haut_struct, t_sw = 0, np.nan, np.nan, np.nan, -1
        for t in range(7, n):
            if not (a[t] == a[t] and c[t] == c[t] and creux[t] == creux[t]):
                etat = 0
                continue
            if etat in (0, 1) and lo[t] < creux[t]:
                if etat == 0:
                    S, bas_sweep, haut_struct = creux[t], lo[t], float(np.nanmax(h[t - 6:t]))
                else:
                    bas_sweep = min(bas_sweep, lo[t])
                if c[t] > S:
                    etat, t_sw = 2, t
                else:
                    etat = 1 if etat == 0 else 0    # réintégration permise à la bougie suivante seulement
                continue
            if etat == 1:
                etat, t_sw = (2, t) if c[t] > S else (0, -1)
                continue
            if etat == 2:
                if t - t_sw > int(self.p["fenetre"]) or lo[t] < bas_sweep:
                    etat = 0
                elif c[t] > haut_struct:
                    entry[t], stop[t], niveau[t] = True, bas_sweep - 0.25 * a[t], S
                    etat = 0
        niv = pd.Series(niveau).ffill().to_numpy()
        with np.errstate(invalid="ignore"):
            sous = c < niv
        exit_ = _bool(sous & np.roll(sous, 1))
        exit_[0] = False
        return SignauxPro(entry, exit_, np.full(n, 0.5), max(1, int(self.p["max_heures"] * HEURE_MS // pas)), stop)


def vwap_jour(df: pd.DataFrame) -> np.ndarray:
    o, h, lo, c, v = _base(df)
    jour = df.index.to_numpy(dtype=np.int64) // JOUR_MS
    tp = (h + lo + c) / 3
    pv = pd.Series(np.nan_to_num(tp * v)).groupby(jour).cumsum().to_numpy()
    vv = pd.Series(np.nan_to_num(v)).groupby(jour).cumsum().to_numpy()
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.where(vv > 0, pv / vv, np.nan)


class VwapPullback(_Pro):
    name = "vwap_pullback"
    DEFAUTS = {"vol_min": 1.0, "max_heures": 12}

    def signals(self, df: pd.DataFrame) -> SignauxPro:
        pas, idx, a = _ctx(df)
        o, h, lo, c, v = _base(df)
        vw = vwap_jour(df)
        tendance = _ema_h1(df, pas, idx, 50) > _ema_h1(df, pas, idx, 200)
        with np.errstate(invalid="ignore"):
            au_dessus = pd.Series((c > vw).astype(float)).rolling(16, min_periods=16).mean().to_numpy() >= 0.7
            bas4 = pd.Series(lo).rolling(4, min_periods=4).min().to_numpy()
            min_c4 = pd.Series(c - vw).rolling(4, min_periods=4).min().to_numpy()
            repli = (bas4 <= vw + 0.25 * a) & (min_c4 >= -0.5 * a)
            reprise = (c > np.roll(h, 1)) & (ind.rel_volume(v, 20) >= float(self.p["vol_min"])) & (c > vw)
            entry = _bool(tendance & au_dessus & repli & reprise)
            sous = c < vw
        entry[0] = False
        exit_ = _bool(sous & np.roll(sous, 1))
        exit_[0] = False
        return SignauxPro(entry, exit_, np.full(len(c), 0.5), max(1, int(self.p["max_heures"] * HEURE_MS // pas)),
                          np.where(entry, bas4 - 0.25 * a, np.nan))


SEANCES = {"asie": ("Asia/Tokyo", 9, 0), "europe": ("Europe/London", 8, 0), "etats_unis": ("America/New_York", 9, 30)}


def ouvertures_utc(seance: str, debut_ms: int, fin_ms: int) -> list[int]:
    """Heures d'ouverture de la séance en ms UTC, JOUR PAR JOUR (changements d'heure inclus), jours ouvrés seulement
    pour la référence boursière (le marché crypto, lui, est ouvert 24 h/24 : la séance sert de repère d'activité)."""
    tz, hh, mm = SEANCES[seance]
    z = ZoneInfo(tz)
    d = datetime.fromtimestamp(debut_ms / 1000, UTC).date() - timedelta(days=1)
    fin = datetime.fromtimestamp(fin_ms / 1000, UTC).date() + timedelta(days=1)
    out = []
    while d <= fin:
        if d.weekday() < 5:
            loc = datetime(d.year, d.month, d.day, hh, mm, tzinfo=z)
            out.append(int(loc.astimezone(UTC).timestamp() * 1000))
        d += timedelta(days=1)
    return out


class OpeningRange(_Pro):
    name = "opening_range"
    DEFAUTS = {"seances": ("asie", "europe", "etats_unis"), "minutes_plage": 60, "fenetre_h": 4, "vol_min": 1.5,
               "compression": True, "max_heures": 8}

    def signals(self, df: pd.DataFrame) -> SignauxPro:
        pas, idx, a = _ctx(df)
        o, h, lo, c, v = _base(df)
        n = len(c)
        rv = ind.rel_volume(v, 20)
        entry, stop = np.zeros(n, bool), np.full(n, np.nan)
        milieu = np.full(n, np.nan)
        plage_ms = int(self.p["minutes_plage"]) * 60_000
        if n == 0 or pas > plage_ms:
            return SignauxPro(entry, entry.copy(), np.zeros(n), 1, stop)
        for s in self.p["seances"]:
            largeurs: list[float] = []
            for t0 in ouvertures_utc(s, int(idx[0]), int(idx[-1])):
                a0, a1 = np.searchsorted(idx, t0), np.searchsorted(idx, t0 + plage_ms)
                if a1 - a0 != plage_ms // pas:          # plage incomplète (trou) : séance ignorée, rien n'est imputé
                    continue
                ph, pb = float(np.max(h[a0:a1])), float(np.min(lo[a0:a1]))
                larg = (ph - pb) / max(1e-12, c[a1 - 1])
                compressee = len(largeurs) >= 20 and larg <= float(np.median(largeurs[-20:]))
                largeurs.append(larg)
                if self.p["compression"] and not compressee:
                    continue
                b1 = np.searchsorted(idx, t0 + plage_ms + int(self.p["fenetre_h"]) * HEURE_MS)
                for t in range(int(a1), min(int(b1), n)):
                    if c[t] > ph:
                        if rv[t] >= float(self.p["vol_min"]):
                            entry[t], stop[t], milieu[t] = True, pb, (ph + pb) / 2
                        break                       # seule la PREMIÈRE clôture au-dessus est examinée
        mil = pd.Series(milieu).ffill().to_numpy()
        with np.errstate(invalid="ignore"):
            exit_ = _bool(c < mil)
        return SignauxPro(entry, exit_, np.full(n, 0.5), max(1, int(self.p["max_heures"] * HEURE_MS // pas)), stop)


def profil_volume(h: np.ndarray, lo: np.ndarray, v: np.ndarray, classes: int = 40) -> dict[str, float] | None:
    """POC, VAL, VAH (zone de valeur 70 %) et nombres de HVN/LVN d'une fenêtre de bougies."""
    ok = np.isfinite(h) & np.isfinite(lo) & np.isfinite(v)
    if ok.sum() < 10:
        return None
    h, lo, v = h[ok], lo[ok], v[ok]
    pmin, pmax = float(lo.min()), float(h.max())
    if pmax <= pmin:
        return None
    bords = np.linspace(pmin, pmax, classes + 1)
    bas, haut = bords[:-1][None, :], bords[1:][None, :]
    chev = np.clip(np.minimum(h[:, None], haut) - np.maximum(lo[:, None], bas), 0, None)
    larg = np.maximum(h - lo, (pmax - pmin) / classes / 10)[:, None]
    prof = (chev / larg * v[:, None]).sum(axis=0)
    if prof.sum() <= 0:
        return None
    k = int(np.argmax(prof))
    g, d, tot = k, k, prof[k]
    while tot < 0.7 * prof.sum():
        pg = prof[g - 1] if g > 0 else -1
        pd_ = prof[d + 1] if d < classes - 1 else -1
        if pg >= pd_:
            g -= 1
            tot += pg
        else:
            d += 1
            tot += pd_
    milieux = (bords[:-1] + bords[1:]) / 2
    loc_max = (prof[1:-1] > prof[:-2]) & (prof[1:-1] > prof[2:])
    loc_min = (prof[1:-1] < prof[:-2]) & (prof[1:-1] < prof[2:])
    return {"poc": float(milieux[k]), "val": float(bords[g]), "vah": float(bords[d + 1]),
            "hvn": int(loc_max.sum()), "lvn": int(loc_min.sum())}


def colonnes_flux(trades: pd.DataFrame, idx: np.ndarray, pas_ms: int, quantile_gros: float = 0.995) -> pd.DataFrame:
    """Agrège des TRANSACTIONS publiques réelles (timestamp ms, amount, price, side du preneur) sur la grille des
    bougies : volume acheteur/vendeur, delta, CVD (cumulé depuis le début de la collecte), gros achats/ventes nets (transactions ≥ quantile `quantile_gros` des
    montants en euros des 7 JOURS PRÉCÉDENTS — seuil causal). Bougies sans transaction : 0 ; hors période couverte : NaN."""
    t = trades.sort_values("timestamp")
    ts = t["timestamp"].to_numpy(dtype=np.int64)
    eur = t["amount"].to_numpy(float) * t["price"].to_numpy(float)
    q = t["amount"].astype(float)
    signe = np.where(t["side"].to_numpy() == "buy", 1.0, -1.0)
    seuil = pd.Series(eur, index=pd.to_datetime(ts, unit="ms")).rolling("7D", min_periods=500).quantile(
        quantile_gros).shift(1).to_numpy()
    gros = np.nan_to_num(eur >= seuil, nan=0.0).astype(bool)
    barre = (ts // pas_ms) * pas_ms
    f = pd.DataFrame({"barre": barre, "achat": np.where(signe > 0, q, 0.0), "vente": np.where(signe < 0, q, 0.0),
                      "gros_net_eur": np.where(gros, signe * eur, 0.0), "n": 1})
    g = f.groupby("barre").sum()
    out = g.reindex(idx).fillna(0.0)
    # prudence : la première et la dernière bougie touchées par la collecte peuvent être PARTIELLES → inconnues (NaN)
    couvert = ((idx >= barre.min() + pas_ms) & (idx < barre.max())) if len(ts) else np.zeros(len(idx), bool)
    out.loc[~couvert, :] = np.nan
    out["delta"] = out["achat"] - out["vente"]
    out["cvd"] = out["delta"].cumsum()
    out.index = idx
    return out[["achat", "vente", "delta", "cvd", "gros_net_eur", "n"]]


class VolumeProfile(_Pro):
    name = "volume_profile"
    DEFAUTS = {"n_profil": 96, "pas_calcul": 4, "flux": False, "gros": False, "max_heures": 24}

    def signals(self, df: pd.DataFrame) -> SignauxPro:
        pas, idx, a = _ctx(df)
        o, h, lo, c, v = _base(df)
        n, w, k = len(c), int(self.p["n_profil"]), int(self.p["pas_calcul"])
        poc, val = np.full(n, np.nan), np.full(n, np.nan)
        for t in range(w - 1, n, k):
            pr = profil_volume(h[t - w + 1:t + 1], lo[t - w + 1:t + 1], v[t - w + 1:t + 1])
            if pr:
                poc[t:t + k], val[t:t + k] = pr["poc"], pr["val"]   # profil connu à la clôture de t, utilisé de t à t+k−1
        with np.errstate(invalid="ignore"):
            entry = (lo <= val) & (c > val) & (c > o)
            if self.p["flux"] or self.p["gros"]:
                if "delta" not in df.columns:
                    entry = np.zeros(n, bool)               # pas de transactions réelles : AUCUN signal (rien d'inventé)
                else:
                    d, cvd, ve = (df[x].to_numpy(dtype=float) for x in ("delta", "cvd", "vente"))
                    if self.p["flux"]:
                        moy_v = pd.Series(ve).rolling(20, min_periods=10).mean().shift(1).to_numpy()
                        absorption = (ve >= 1.5 * moy_v) & (c >= o)
                        entry &= (d > 0) & (cvd - np.roll(cvd, 4) > 0) & absorption
                    if self.p["gros"]:
                        gn = pd.Series(df["gros_net_eur"].to_numpy(float)).rolling(4, min_periods=4).sum().to_numpy()
                        entry &= gn > 0
            entry = _bool(entry)
            atteint = c >= poc
            sous = c < val - 0.5 * a
        exit_ = _bool(atteint | (sous & np.roll(sous, 1)))
        return SignauxPro(entry, exit_, np.full(n, 0.5), max(1, int(self.p["max_heures"] * HEURE_MS // pas)),
                          np.where(entry, lo - 0.25 * a, np.nan))


def keltner(c: np.ndarray, h: np.ndarray, lo: np.ndarray, n: int = 20, k: float = 1.5) -> tuple[np.ndarray, ...]:
    m = ind.ema(c, n)
    a = ind.atr(h, lo, c, n)
    return m - k * a, m, m + k * a


class MeanReversionPro(_Pro):
    name = "mean_reversion_pro"
    DEFAUTS = {"rsi_max": 30.0, "max_heures": 24}

    def signals(self, df: pd.DataFrame) -> SignauxPro:
        pas, idx, a = _ctx(df)
        o, h, lo, c, v = _base(df)
        bb_b, bb_m, bb_h = ind.bollinger(c, 20, 2.0)
        kc_b, _, _ = keltner(c, h, lo)
        r = ind.rsi(c, 14)
        adx1 = _adx_h1(df, pas, idx)
        with np.errstate(invalid="ignore", divide="ignore"):
            bbw = (bb_h - bb_b) / bb_m
            qb = pd.Series(bbw).shift(1).rolling(500, min_periods=100).quantile(0.2).to_numpy()
            qh = pd.Series(bbw).shift(1).rolling(500, min_periods=100).quantile(0.8).to_numpy()
            e50 = ind.ema(c, 50)
            plat = np.abs(e50 - np.roll(e50, 24)) < a
            plat[:24] = False
            rng = (adx1 < 20) & (bbw > qb) & (bbw < qh) & plat
            exces = (c < bb_b) & (c < kc_b) & (r < float(self.p["rsi_max"]))
            entry = _bool(np.roll(exces, 1) & (c > np.roll(c, 1)) & rng)
            entry[0] = False
            exit_ = _bool((c >= bb_m) | (adx1 > 30))
            bas3 = pd.Series(lo).rolling(3, min_periods=3).min().to_numpy()
        return SignauxPro(entry, exit_, np.full(len(c), 0.5), max(1, int(self.p["max_heures"] * HEURE_MS // pas)),
                          np.where(entry, bas3 - 0.5 * a, np.nan))


class MomentumSqueeze(_Pro):
    name = "momentum_squeeze"
    DEFAUTS = {"min_compression": 6, "vol_min": 1.5, "max_heures": 24}

    def signals(self, df: pd.DataFrame) -> SignauxPro:
        pas, idx, a = _ctx(df)
        o, h, lo, c, v = _base(df)
        bb_b, bb_m, bb_h = ind.bollinger(c, 20, 2.0)
        kc_b, kc_m, kc_h = keltner(c, h, lo)
        rv = ind.rel_volume(v, 20)
        with np.errstate(invalid="ignore"):
            sq = _bool((bb_b > kc_b) & (bb_h < kc_h))
        n = len(c)
        entry, stop = np.zeros(n, bool), np.full(n, np.nan)
        run, t_rel, hh, ll = 0, -10, np.nan, np.nan
        for t in range(1, n):
            if sq[t]:
                run += 1
                continue
            if run >= int(self.p["min_compression"]):
                d = t - run
                t_rel, hh, ll = t, float(np.max(h[d:t])), float(np.min(lo[d:t]))
            run = 0
            if 0 <= t - t_rel <= 3 and c[t] > hh and c[t] > bb_m[t] and rv[t] >= float(self.p["vol_min"]):
                entry[t], stop[t] = True, ll - 0.25 * a[t]
                t_rel = -10
        with np.errstate(invalid="ignore"):
            exit_ = _bool(c < kc_m)
        return SignauxPro(entry, exit_, np.full(n, 0.5), max(1, int(self.p["max_heures"] * HEURE_MS // pas)), stop)


def adf_t(x: np.ndarray) -> float:
    """Statistique t de Dickey-Fuller (sans retard ni tendance) : Δx_t = γ x_{t−1} + e."""
    x = x[np.isfinite(x)]
    if len(x) < 50:
        return np.nan
    y, z = np.diff(x), x[:-1] - x[:-1].mean()
    den = float(z @ z)
    if den <= 0:
        return np.nan
    g = float(z @ (y - y.mean())) / den
    res = (y - y.mean()) - g * z
    se = np.sqrt(float(res @ res) / max(1, len(y) - 2) / den)
    return g / se if se > 0 else np.nan


def ecart_paire(a: pd.DataFrame, b: pd.DataFrame, fenetre: int = 720, tous: int = 24) -> pd.DataFrame:
    """Écart log A − β log B − α avec β, α, ADF et moyenne/écart-type estimés sur les `fenetre` heures PASSÉES
    (réestimés toutes les `tous` heures, appliqués aux heures SUIVANTES seulement)."""
    j = a[["close"]].join(b[["close"]], how="inner", lsuffix="_a", rsuffix="_b")
    la, lb = np.log(j["close_a"].to_numpy(float)), np.log(j["close_b"].to_numpy(float))
    n = len(j)
    beta, alpha, adf, mu, sd = (np.full(n, np.nan) for _ in range(5))
    for t in range(fenetre, n, tous):
        xa, xb = la[t - fenetre:t], lb[t - fenetre:t]
        if not (np.isfinite(xa).all() and np.isfinite(xb).all()) or np.var(xb) <= 0:
            continue
        bt = float(np.cov(xa, xb, ddof=0)[0, 1] / np.var(xb))
        al = float(xa.mean() - bt * xb.mean())
        res = xa - bt * xb - al
        sl = slice(t, min(n, t + tous))
        beta[sl], alpha[sl], adf[sl], mu[sl], sd[sl] = bt, al, adf_t(res), res.mean(), res.std()
    s = la - beta * lb - alpha
    ra, rb = np.diff(la, prepend=np.nan), np.diff(lb, prepend=np.nan)
    corr = pd.Series(ra).rolling(168, min_periods=120).corr(pd.Series(rb)).to_numpy()
    with np.errstate(invalid="ignore", divide="ignore"):
        z = (s - mu) / sd
    return pd.DataFrame({"z": z, "beta": beta, "adf": adf, "corr": corr, "la": la, "lb": lb}, index=j.index)


class Paires(_Pro):
    """Jambe ACHETEUSE A d'une valeur relative A/B (au comptant). `partenaire` = bougies 1 h de B (même grille)."""

    name = "paires"
    DEFAUTS = {"z_entree": 2.0, "adf_max": -3.0, "corr_min": 0.6, "fenetre": 720, "max_heures": 120}

    def __init__(self, params: dict[str, Any] | None = None, partenaire: pd.DataFrame | None = None) -> None:
        super().__init__(params)
        self.partenaire = partenaire

    def signals(self, df: pd.DataFrame) -> SignauxPro:
        n = len(df)
        if self.partenaire is None:
            z0 = np.zeros(n, bool)
            return SignauxPro(z0, z0.copy(), np.zeros(n), 1, None)
        e = ecart_paire(df, self.partenaire, int(self.p["fenetre"])).reindex(df.index)
        z, adf, corr = (e[k].to_numpy(float) for k in ("z", "adf", "corr"))
        with np.errstate(invalid="ignore"):
            lien = (adf <= float(self.p["adf_max"])) & (corr >= float(self.p["corr_min"]))
            entry = _bool((z < -float(self.p["z_entree"])) & lien)
            rupture = (corr < 0.4) | (adf > float(self.p["adf_max"]) + 0.5) | (z < -4)
            exit_ = _bool((z > -0.5) | rupture)
        self.ecart = e
        return SignauxPro(entry, exit_, np.full(n, 0.5), int(self.p["max_heures"] * HEURE_MS // pas_base(df)), None)


def paire_longue_courte(ecart: pd.DataFrame, i_entree: int, i_sortie: int, frais: float, cout_ordre: float) -> float:
    """Rendement THÉORIQUE long A / court β B (NON EXÉCUTABLE au comptant : vente à découvert ; coûts d'emprunt non
    modélisés) entre deux indices de la grille ; 4 ordres payés."""
    la, lb, bt = ecart["la"].to_numpy(float), ecart["lb"].to_numpy(float), float(ecart["beta"].iloc[i_entree])
    ra, rb = np.expm1(la[i_sortie] - la[i_entree]), np.expm1(lb[i_sortie] - lb[i_entree])
    return float((ra - bt * rb) / (1 + abs(bt)) - 2 * (frais + cout_ordre))


STRATEGIES_PRO = {c.name: c for c in (BreakRetest, LiquiditySweep, VwapPullback, OpeningRange, VolumeProfile,
                                      MeanReversionPro, MomentumSqueeze, Paires)}

# Sélection PRÉ-ENREGISTRÉE (fixée avant toute mesure) : quelles stratégies sont appropriées à quel régime. Achat au
# comptant seulement : en tendance baissière et en volatilité excessive, la sélection est de RESTER EN EUROS.
SELECTION: dict[str, tuple[str, ...]] = {
    "haussier": ("break_retest", "vwap_pullback", "momentum_squeeze", "opening_range"),
    "compression": ("momentum_squeeze", "opening_range", "break_retest"),
    "consolidation": ("mean_reversion_pro", "liquidity_sweep", "volume_profile", "paires"),
    "baissier": (),
    "volatilite_excessive": (),
    "indetermine": (),
}


def filtrer_regime(sig: Signals, regime: np.ndarray, nom: str) -> Signals:
    """Garde un signal seulement si le régime CONNU à sa clôture fait partie de ceux de la stratégie."""
    ok = np.isin(regime, [r for r, noms in SELECTION.items() if nom in noms])
    return SignauxPro(sig.entry & ok, sig.exit, sig.strength, sig.max_bars, getattr(sig, "stop", None))


__all__ = ["ACTIVES_PAR_DEFAUT", "SELECTION", "STRATEGIES_PRO", "SignauxPro", "colonnes_flux", "ecart_paire",
           "filtrer_regime", "paire_longue_courte", "profil_volume"]
