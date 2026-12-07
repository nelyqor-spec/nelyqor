"""PATCH 23 (refonte) — décision CONTINUE : séries horaires GLISSANTES construites sur des bougies courtes clôturées.

Constat (audit) : le moteur ne lisait que des bougies 1 h clôturées. Leur clôture arrive pour TOUS les marchés en même
temps (HH:00) ; les signaux de tous les marchés changeaient donc à la même minute et les achats se regroupaient juste
après l'heure pleine. Entre deux heures, rien de nouveau n'était lu (seuls les stops natifs et la surveillance à la
seconde réagissaient).

Ici : un tampon de bougies COURTES (5 min par défaut) CLÔTURÉES par marché. À chaque nouvelle bougie courte clôturée
(ancrage A), une série horaire « glissante » est construite : bougies d'une heure se terminant en A, A − 1 h, A − 2 h…,
chacune agrégée exactement de 12 bougies 5 min clôturées (ouverture de la première, plus haut/plus bas des 12, clôture
de la dernière, volume cumulé). C'est une suite horaire ordinaire, simplement décalée : les stratégies, leurs
paramètres et les règles de cycle s'y appliquent SANS modification. Les bougies plus anciennes que le tampon sont les
bougies horaires clôturées de la base, raccordées avant la première bougie glissante (jamais de recouvrement).

Aucune bougie en formation n'est lue (contrat « reçue et clôturée ≤ décision »). Une bougie courte absente chez Bitvavo
(aucune transaction) prend la clôture précédente, volume nul — ce qui s'est réellement passé sur le marché.
"""
from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

HEURE_MS = 3_600_000
PAS_MS = 300_000                    # bougies courtes de 5 min (intervalle Bitvavo « 5m »)
INTERVALLE = "5m"
CAPACITE = 1440                     # 120 h de bougies 5 min : une seule requête Bitvavo au premier chargement
# une lecture faite au moins 30 s après la fin d'un créneau CONFIRME ce créneau : s'il n'y a pas de bougie, le marché
# n'a pas eu de transaction (Bitvavo n'envoie pas de bougie vide) -> clôture inchangée, volume nul. Une bougie publiée
# plus tard remplace ce créneau (révision comptée). Au plus 2 lectures par créneau et par marché.
DELAI_CONFIRMATION_MS = 30_000
MIN_BARRES_GLISSANTES = 24          # en dessous, la série glissante n'est pas utilisée (repli sur les bougies horaires)
HORIZONS_MIN = (5, 10, 15, 30, 60)  # horizons courts lus à la décision (10 min construites depuis les bougies 5 min)


class TamponCourt:
    """Bougies courtes CLÔTURÉES d'un marché, en mémoire (aucune écriture en base, aucun téléchargement répété).
    Stockage compact : un tableau par colonne (≈ 70 Ko pour 1440 bougies)."""

    COLS = ("open", "high", "low", "close", "volume")

    def __init__(self, pas_ms: int = PAS_MS, capacite: int = CAPACITE) -> None:
        self.pas_ms, self.capacite = pas_ms, capacite
        self.df = pd.DataFrame(columns=list(self.COLS), dtype=float, index=pd.Index([], dtype="int64"))
        self.recu_ms = 0
        self.confirme_ms = 0
        self.revisions = 0
        self._cache: tuple[int, pd.DataFrame] | None = None

    def integrer(self, rows: list[list[Any]], maintenant_ms: int) -> int:
        """Ajoute les bougies Bitvavo CLÔTURÉES (la bougie en cours est exclue). Une bougie révisée par la source
        remplace l'ancienne et est comptée. Renvoie le nombre de bougies nouvelles ou révisées."""
        self.recu_ms = maintenant_ms
        conf = (maintenant_ms - DELAI_CONFIRMATION_MS) // self.pas_ms * self.pas_ms
        if conf > self.confirme_ms:
            self.confirme_ms = conf
            self._cache = None
        clos = [r for r in rows if int(r[0]) + self.pas_ms <= maintenant_ms]
        if not clos:
            return 0
        neuf = pd.DataFrame([[float(x) for x in r[1:6]] for r in clos], columns=list(self.COLS),
                            index=pd.Index([int(r[0]) for r in clos], dtype="int64"))
        neuf = neuf[~neuf.index.duplicated(keep="last")]
        communs = neuf.index.intersection(self.df.index)
        identiques = (neuf.loc[communs] == self.df.loc[communs]).all(axis=1) if len(communs) else pd.Series(dtype=bool)
        self.revisions += int((~identiques).sum()) if len(communs) else 0
        n = len(neuf) - (int(identiques.sum()) if len(communs) else 0)
        if n:
            base = self.df[~self.df.index.isin(neuf.index)]
            self.df = (pd.concat([base, neuf]) if len(base) else neuf).sort_index().iloc[-self.capacite:]
            self._cache = None
        return n

    def fin_ms(self) -> int | None:
        """Clôture de la dernière bougie courte connue (ancrage de la décision)."""
        return max(int(self.df.index[-1]) + self.pas_ms, self.confirme_ms) if len(self.df) else None

    def a_relire(self, maintenant_ms: int) -> bool:
        """Vrai si un créneau clôturé n'est ni reçu ni confirmé (au plus 2 lectures par créneau)."""
        fin = self.fin_ms()
        return fin is None or fin < maintenant_ms // self.pas_ms * self.pas_ms

    def manquantes(self, maintenant_ms: int) -> int:
        """Bougies clôturées depuis la dernière connue : taille de la prochaine requête (bornée)."""
        fin = self.fin_ms()
        if fin is None:
            return self.capacite
        return max(0, (maintenant_ms // self.pas_ms * self.pas_ms - fin) // self.pas_ms)

    def frame(self) -> pd.DataFrame:
        """Grille complète au pas (minutes sans transaction comblées : clôture précédente, volume nul)."""
        fin = self.fin_ms() or 0
        if self._cache is not None and self._cache[0] == fin:
            return self._cache[1]
        df = grille_df(self.df, self.pas_ms, fin)
        self._cache = (fin, df)
        return df


def grille_df(df: pd.DataFrame, pas_ms: int, fin_ms: int | None = None) -> pd.DataFrame:
    """Grille au pas jusqu'à `fin_ms` (créneaux confirmés sans transaction compris)."""
    if df.empty:
        return df.copy()
    fin = max(int(df.index[-1]) + pas_ms, fin_ms or 0)
    idx = np.arange(int(df.index[0]), fin, pas_ms, dtype="int64")
    g = df.reindex(idx)
    absent = g["close"].isna()
    if absent.any():
        g["close"] = g["close"].ffill()
        for c in ("open", "high", "low"):
            g.loc[absent, c] = g.loc[absent, "close"]
        g.loc[absent, "volume"] = 0.0
    return g


def grille(bougies: dict[int, tuple[float, float, float, float, float]], pas_ms: int) -> pd.DataFrame:
    cols = ["open", "high", "low", "close", "volume"]
    if not bougies:
        return pd.DataFrame(columns=cols, dtype=float)
    ts = sorted(bougies)
    return grille_df(pd.DataFrame([bougies[t] for t in ts], index=pd.Index(ts, dtype="int64"), columns=cols), pas_ms)


def barres_glissantes(court: pd.DataFrame, pas_ms: int = PAS_MS) -> pd.DataFrame:
    """Bougies d'une heure se terminant à la DERNIÈRE bougie courte clôturée, puis 1 h, 2 h… avant.
    Index = ouverture de la bougie horaire (ms), comme les bougies horaires de la base."""
    n = HEURE_MS // pas_ms
    k = len(court) // n
    if k == 0:
        return pd.DataFrame(columns=["open", "high", "low", "close", "volume"], dtype=float)
    g = court.iloc[len(court) - k * n:]
    o = g["open"].to_numpy(float).reshape(k, n)
    h = g["high"].to_numpy(float).reshape(k, n)
    lo = g["low"].to_numpy(float).reshape(k, n)
    c = g["close"].to_numpy(float).reshape(k, n)
    v = g["volume"].to_numpy(float).reshape(k, n)
    t = g.index.to_numpy(dtype="int64").reshape(k, n)[:, 0]
    return pd.DataFrame({"open": o[:, 0], "high": h.max(axis=1), "low": lo.min(axis=1), "close": c[:, -1],
                         "volume": v.sum(axis=1)}, index=pd.Index(t, dtype="int64"))


def serie_glissante(horaire: pd.DataFrame, court: pd.DataFrame, pas_ms: int = PAS_MS,
                    min_barres: int = MIN_BARRES_GLISSANTES) -> pd.DataFrame | None:
    """Série horaire glissante raccordée : bougies horaires clôturées de la base qui se TERMINENT avant la première
    bougie glissante, puis les bougies glissantes. None si le tampon court est trop court pour être utile."""
    gl = barres_glissantes(court, pas_ms)
    if len(gl) < min_barres:
        return None
    debut = int(gl.index[0])
    anc = horaire[horaire.index.to_numpy(dtype="int64") + HEURE_MS <= debut]
    out = pd.concat([anc[["open", "high", "low", "close", "volume"]], gl]) if len(anc) else gl
    return out


def horizons(court: pd.DataFrame, pas_ms: int = PAS_MS, horizons_min: tuple[int, ...] = HORIZONS_MIN
             ) -> dict[str, Any]:
    """Lecture des horizons courts à partir des bougies courtes CLÔTURÉES uniquement : pour chaque horizon, dernière
    bougie complète (alignée sur l'horloge), variation et position par rapport à sa moyenne exponentielle (20)."""
    out: dict[str, Any] = {}
    if court.empty:
        return out
    t = court.index.to_numpy(dtype="int64")
    fin_connue = int(t[-1]) + pas_ms
    for n in horizons_min:
        pas = n * 60_000
        if pas % pas_ms:
            continue
        grp = t // pas
        g = court.groupby(grp)
        taille = g.size()
        df = pd.DataFrame({"o": g["open"].first(), "c": g["close"].last()})
        df = df[(taille == pas // pas_ms) & (df.index.to_numpy() * pas + pas <= fin_connue)]
        if df.empty:
            continue
        ema = df["c"].ewm(span=20, adjust=False).mean()
        dern = df.iloc[-1]
        out[f"{n}m" if n < 60 else "1h"] = {
            "fin_ms": int(df.index[-1]) * pas + pas, "variation": float(dern["c"] / dern["o"] - 1),
            "tendance": ("haussière" if dern["c"] > ema.iloc[-1] else "baissière") if len(df) >= 20 else "indéterminée"}
    return out
