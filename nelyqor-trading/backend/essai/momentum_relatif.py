"""PATCH 16 — momentum relatif (base expérimentale court terme), LABORATOIRE UNIQUEMENT.

Spécification R16 (recherches du 5 décembre, PDF cumulatif p. 76), reprise sans optimisation :
  * bêta et σ résiduel par MCO avec constante sur les ``calib`` (60) log-rendements de 15 min QUI PRÉCÈDENT la fenêtre
    de signal ; σ corrigé des degrés de liberté (n − 2) ;
  * score M1 = S = Σ (r_actif − β·r_BTC) sur les ``signal`` (4) dernières barres ; M2 = Z = S / (σ·√signal) ;
    M3 = moyenne des rangs de S et Z (poids fixes 50/50) ; ABS = rendement absolu (témoin de classement) ;
  * garde commune : S > 0 ET rendement absolu > 0 ; égalité en tête -> ABSTENTION (aucun départage alphabétique) ;
  * décision à la clôture de la barre k, exécution au plus tôt à la clôture de k + ``delai`` (latence de réception),
    sortie fixe ``detention`` barres plus tard (témoin F des R05–R07) ;
  * politique A : clôturer puis rouvrir ; politique B : CONSERVER si le même actif reste premier et admissible
    (R12 : supprime les allers-retours inutiles sans changer le choix d'actif).

Causalité : le score à l'instant k n'utilise que les barres ≤ k ; une barre absente, non finie ou en double rend le
marché inadmissible à cet instant (pas d'imputation). Coûts multiplicatifs (1 − c) à CHAQUE exécution.
Rien ici ne passe d'ordre : simulation d'épisodes à notionnel unique, réinvesti, sans carnet ni stop natif.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd

FACTEUR = "BTC-EUR"
METHODES = ("M1", "M2", "M3", "ABS")


@dataclass(frozen=True)
class Protocole:
    calib: int = 60
    signal: int = 4
    delai: int = 1              # barres entre la décision (clôture k) et l'exécution
    detention: int = 4          # barres de détention (sortie fixe, témoin F)
    espacement: int = 5         # une décision toutes les N barres (R11 : 75 min)
    politique: str = "A"        # A = clôturer/rouvrir ; B = maintien si même actif premier et admissible
    var_min: float = 1e-12      # variance minimale du facteur (sinon bêta indéfini -> inadmissible)


def log_rendements(closes: pd.DataFrame) -> pd.DataFrame:
    """Log-rendements par barre ; NaN si l'une des deux clôtures manque ou n'est pas strictement positive."""
    c = closes.where(closes > 0)
    return np.log(c).diff()


def scores_a(lr: pd.DataFrame, k: int, p: Protocole, facteur: str = FACTEUR) -> pd.DataFrame:
    """Scores de chaque actif à la clôture de la barre d'indice ``k`` (n'utilise QUE les lignes ≤ k).

    Retourne un tableau (index = marchés admissibles) : S, Z, abs, beta, sigma. Un marché est inadmissible si l'une des
    ``calib + signal`` barres requises (actif ou facteur) est absente ou non finie."""
    debut = k - p.calib - p.signal + 1
    if debut < 1 or facteur not in lr.columns:
        return pd.DataFrame(columns=["S", "Z", "abs", "beta", "sigma"])
    fen = lr.iloc[debut:k + 1]
    f = fen[facteur].to_numpy(float)
    if not np.all(np.isfinite(f)):
        return pd.DataFrame(columns=["S", "Z", "abs", "beta", "sigma"])
    fc, fs = f[:p.calib], f[p.calib:]
    vf = float(np.var(fc))
    if vf <= p.var_min:
        return pd.DataFrame(columns=["S", "Z", "abs", "beta", "sigma"])
    lignes = {}
    for m in fen.columns:
        if m == facteur:
            continue
        a = fen[m].to_numpy(float)
        if not np.all(np.isfinite(a)):
            continue
        ac, as_ = a[:p.calib], a[p.calib:]
        beta = float(np.cov(ac, fc, bias=True)[0, 1] / vf)
        alpha = float(ac.mean() - beta * fc.mean())
        res = ac - alpha - beta * fc
        sigma = float(np.sqrt(np.sum(res ** 2) / (p.calib - 2)))
        s = float(np.sum(as_ - beta * fs))           # l'intercept n'est PAS retranché (dérive propre conservée, R02)
        z = s / (sigma * np.sqrt(p.signal)) if sigma > 0 else np.nan
        if not np.isfinite(z):
            continue
        lignes[m] = {"S": s, "Z": z, "abs": float(np.sum(as_)), "beta": beta, "sigma": sigma}
    return pd.DataFrame.from_dict(lignes, orient="index", columns=["S", "Z", "abs", "beta", "sigma"])


def choisir(sc: pd.DataFrame, methode: str) -> str | None:
    """Actif retenu, ou None (abstention) : garde S > 0 et abs > 0 ; égalité stricte en tête -> abstention."""
    if methode not in METHODES:
        raise ValueError(methode)
    ok = sc[(sc["S"] > 0) & (sc["abs"] > 0)] if len(sc) else sc
    if not len(ok):
        return None
    if methode == "M1":
        cle = ok["S"]
    elif methode == "M2":
        cle = ok["Z"]
    elif methode == "ABS":
        cle = ok["abs"]
    else:                      # M3 : rang moyen (rangs moyens en cas d'égalité), calculé parmi les admissibles
        cle = (ok["S"].rank(method="average") + ok["Z"].rank(method="average")) / 2
    top = cle.max()
    tete = cle.index[cle == top]
    return None if len(tete) != 1 else str(tete[0])


@dataclass
class Resultat:
    methode: str
    cout: float
    capital: float
    valeur_finale: float
    achats: int
    ventes: int
    decisions: int
    abstentions: int
    baisse_max: float
    occasions: list[dict[str, Any]] = field(default_factory=list)

    @property
    def resultat_eur(self) -> float:
        return self.valeur_finale - self.capital

    def resume(self) -> dict[str, Any]:
        return {"methode": self.methode, "cout_pb": round(self.cout * 1e4, 2), "capital": self.capital,
                "resultat_eur": round(self.resultat_eur, 4), "achats": self.achats, "ventes": self.ventes,
                "decisions": self.decisions, "abstentions": self.abstentions, "baisse_max": round(self.baisse_max, 5)}


def simuler(closes: pd.DataFrame, methode: str, cout: float, capital: float, p: Protocole,
            debut: int = 0, fin: int | None = None, choix_impose: dict[int, str | None] | None = None) -> Resultat:
    """Rejoue le protocole sur ``closes`` (index temporel régulier, colonnes = marchés dont le facteur).

    ``choix_impose`` (k -> actif) remplace le classement : sert au témoin « hasard apparié » (mêmes instants, mêmes
    délais, même détention). Valorisation et baisse maximale aux points d'exécution (pas intrabougie)."""
    lr = log_rendements(closes)
    px = closes.to_numpy(float)
    cols = {m: i for i, m in enumerate(closes.columns)}
    n = len(closes) if fin is None else min(fin, len(closes))
    v, pic, dd = capital, capital, 0.0
    tenu: str | None = None
    q_prix = 0.0
    sortie_k = -1
    res = Resultat(methode, cout, capital, capital, 0, 0, 0, 0, 0.0)
    k = max(debut, p.calib + p.signal)
    while k + p.delai < n:
        ex = k + p.delai
        if tenu is not None and ex < sortie_k:            # position en cours : rien à décider avant l'échéance
            k += p.espacement
            continue
        if choix_impose is not None:
            choix = choix_impose.get(k)
        else:
            choix = choisir(scores_a(lr, k, p), methode)
        res.decisions += 1
        res.occasions.append({"k": int(k), "ts": int(closes.index[k]), "choix": choix})
        if tenu is not None:                              # échéance : vendre, sauf maintien (politique B)
            if p.politique == "B" and choix == tenu and np.isfinite(px[ex, cols[tenu]]):
                sortie_k = ex + p.detention
                k += p.espacement
                continue
            pv = px[ex, cols[tenu]]
            if not np.isfinite(pv):                      # pas de prix : pas de vente inventée, on attend
                k += 1
                continue
            v = v * (pv / q_prix) * (1 - cout)
            res.ventes += 1
            tenu = None
            pic = max(pic, v)
            dd = min(dd, v / pic - 1)
        if choix is None:
            res.abstentions += 1
            k += p.espacement
            continue
        pa = px[ex, cols[choix]] if choix in cols else np.nan
        if not np.isfinite(pa) or ex + p.detention >= n:
            k += p.espacement
            continue
        v *= (1 - cout)
        tenu, q_prix, sortie_k = choix, pa, ex + p.detention
        res.achats += 1
        k += p.espacement
    if tenu is not None:                                  # fin : valorisation nette (frais de sortie inclus)
        last = closes[tenu].iloc[:n].dropna()
        if len(last):
            v = v * (float(last.iloc[-1]) / q_prix) * (1 - cout)
    pic = max(pic, v)
    dd = min(dd, v / pic - 1)
    res.valeur_finale, res.baisse_max = float(v), float(dd)
    return res


def hasard_apparie(closes: pd.DataFrame, ref: Resultat, cout: float, capital: float, p: Protocole,
                   tirages: int = 100, graine: int = 20261205, debut: int = 0,
                   fin: int | None = None) -> dict[str, float]:
    """Témoin : aux MÊMES instants où ``ref`` a acheté, un actif tiré uniformément parmi les marchés ayant un prix
    fini à l'exécution (graines fixées AVANT calcul, jamais choisies sur le résultat). Médiane et part de tirages au
    moins aussi bons que ``ref``."""
    rng = np.random.default_rng(graine)
    lr_ok = closes.drop(columns=[FACTEUR], errors="ignore")
    instants = [o["k"] for o in ref.occasions if o["choix"] is not None]
    vals = []
    for _ in range(tirages):
        imp: dict[int, str | None] = {}
        for k in instants:
            ex = k + p.delai
            cand = [m for m in lr_ok.columns if ex < len(closes) and np.isfinite(lr_ok[m].iloc[ex])]
            imp[k] = str(rng.choice(cand)) if cand else None
        r = simuler(closes, ref.methode, cout, capital, p, debut=debut, fin=fin, choix_impose=imp)
        vals.append(r.resultat_eur)
    a = np.array(vals)
    return {"mediane": float(np.median(a)), "part_au_moins_aussi_bons": float(np.mean(a >= ref.resultat_eur))}
