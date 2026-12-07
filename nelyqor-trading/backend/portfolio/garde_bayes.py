"""PATCH 25 — garde statistique BAYÉSIENNE PRUDENTE avec MUTUALISATION entre marchés (laboratoire, non activée).

Problème mesuré : la garde du moteur exige, pour CHAQUE couple stratégie × marché, au moins 20 cycles complets passés,
une espérance nette positive et t ≥ max(2, seuil de Bonferroni). Avec 6 stratégies × 165 marchés, le seuil corrigé
vaut ≈ 3,9 : sur 20 à 40 cycles il faudrait une espérance nette de l'ordre de 0,7 à 0,9 écart type PAR position,
ce qui n'existe pratiquement pas sur des rendements de cryptomonnaies. La garde est alors presque toujours fermée, et
l'information des AUTRES marchés (où la même règle a pu être observée des centaines de fois) n'est jamais utilisée.

Alternative étudiée (modèle hiérarchique normal, « bayes empirique ») :
- pour une stratégie, chaque marché j a une espérance nette propre μ_j ; les μ_j sont tirées d'une loi commune
  N(μ0, τ²) (marchés comparables : tous, ou même classe de volatilité) ;
- μ0 et τ² sont estimés sur les cycles TERMINÉS des autres marchés (méthode de DerSimonian-Laird, plancher prudent
  sur τ² : la loi commune ne vaut jamais plus de `n_equiv_max` cycles du marché lui-même) ;
- la loi a posteriori de μ_j combine la loi commune et les cycles du marché j (même 0 cycle : on hérite alors de la
  loi commune, ÉLARGIE de τ² et de l'incertitude sur μ0) ;
- décision : borne basse a posteriori μ_post − z × σ_post > 0, avec z corrigé de Bonferroni sur le nombre de
  STRATÉGIES (l'hypothèse testée est « cette règle a un avantage », mutualisée) et au moins `n_min_total` cycles et
  `marches_min` marchés dans la loi commune.

Rien n'est inventé : sans avantage mutualisé démontré (μ0 non positif ou trop incertain), la loi a posteriori est
tirée vers une valeur non positive et l'achat reste refusé. Ce module est PUR (aucun accès à la base, au réseau ou au
moteur) ; il n'est utilisé que par le laboratoire et par le mode expérimental désactivé par défaut.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from statistics import NormalDist
from typing import Any

import numpy as np


@dataclass(frozen=True)
class ReglesBayes:
    z: float = NormalDist().inv_cdf(1 - 0.10 / 6)   # ≈ 2,13 : Bonferroni sur les 6 stratégies, α = 10 %
    n_min_total: int = 100                         # cycles terminés au moins dans la loi commune
    marches_min: int = 5                           # marchés distincts au moins dans la loi commune
    n_equiv_max: float = 50.0                      # la loi commune ne vaut jamais plus de 50 cycles du marché


def loi_commune_stats(n: np.ndarray, moy: np.ndarray, ss: np.ndarray,
                      n_equiv_max: float = 50.0) -> dict[str, Any] | None:
    """Même calcul que `loi_commune`, à partir des statistiques suffisantes par marché (effectif, moyenne, somme des
    carrés des écarts) — version rapide du laboratoire. Marchés sans cycle ignorés."""
    n, moy, ss = (np.asarray(x, dtype=float) for x in (n, moy, ss))
    ok = n > 0
    n, moy, ss = n[ok], moy[ok], ss[ok]
    if not len(n):
        return None
    n_tot = float(n.sum())
    ddl = n_tot - len(n)
    if ddl <= 0:
        return None
    s2 = float(ss.sum()) / ddl                                 # variance intra-marché commune
    if not s2 > 0:
        return None
    w0 = n / s2
    sw = float(w0.sum())
    mu_fe = float((w0 * moy).sum()) / sw
    q = float((w0 * (moy - mu_fe) ** 2).sum())
    c = sw - float((w0 * w0).sum()) / sw
    tau2 = max(0.0, (q - (len(n) - 1)) / c) if c > 0 else 0.0
    plancher = s2 / n_equiv_max
    tau2 = max(tau2, plancher)                                 # prudence : hétérogénéité jamais supposée nulle
    w = 1.0 / (s2 / n + tau2)
    sw2 = float(w.sum())
    return {"mu0": float((w * moy).sum()) / sw2, "var_mu0": 1.0 / sw2, "tau2": tau2, "sigma2": s2,
            "n_total": int(n_tot), "marches": int(len(n)), "tau2_plancher": plancher}


def loi_commune(groupes: dict[str, np.ndarray], exclure: str | None = None,
                n_equiv_max: float = 50.0) -> dict[str, Any] | None:
    """Loi commune N(μ0, τ²) des espérances par marché, et variance intra-marché σ² (cycles nets).
    `exclure` : marché cible, retiré pour que sa propre loi a priori ne réutilise pas ses données."""
    g = [np.asarray(v, dtype=float) for k, v in groupes.items() if k != exclure and len(v) > 0]
    if not g:
        return None
    return loi_commune_stats(np.array([len(x) for x in g]), np.array([x.mean() for x in g]),
                             np.array([((x - x.mean()) ** 2).sum() for x in g]), n_equiv_max)


def a_posteriori(cible: np.ndarray, loi: dict[str, Any]) -> dict[str, float]:
    """Loi a posteriori de l'espérance nette du marché cible (normale-normale)."""
    x = np.asarray(cible, dtype=float)
    return a_posteriori_resume(len(x), float(np.mean(x)) if len(x) else 0.0, loi)


def a_posteriori_resume(n: int, m_data: float, loi: dict[str, Any]) -> dict[str, float]:
    """Même calcul à partir de l'effectif et de la moyenne des cycles du marché cible."""
    prec_prior = 1.0 / (loi["tau2"] + loi["var_mu0"])
    prec_data = n / loi["sigma2"] if n else 0.0
    m_data = m_data if n else 0.0
    prec = prec_prior + prec_data
    mu = (loi["mu0"] * prec_prior + m_data * prec_data) / prec
    sd = math.sqrt(1.0 / prec)
    return {"moyenne": mu, "ecart_type": sd, "n_marche": float(n), "poids_marche": prec_data / prec,
            "proba_positive": 1 - NormalDist().cdf(-mu / sd) if sd > 0 else float(mu > 0)}


def decider(groupes: dict[str, np.ndarray], cible: str, regles: ReglesBayes | None = None) -> dict[str, Any]:
    """Décision de la garde mutualisée pour le marché `cible` (ses cycles dans `groupes[cible]`, éventuellement vide).
    Renvoie {"accepte": bool, "raison": str, ...}. Ne décide jamais d'un montant."""
    r = regles or ReglesBayes()
    loi = loi_commune(groupes, exclure=cible, n_equiv_max=r.n_equiv_max)
    if loi is None or loi["n_total"] < r.n_min_total or loi["marches"] < r.marches_min:
        n = 0 if loi is None else loi["n_total"]
        return {"accepte": False, "raison": f"loi commune insuffisante ({n} cycles < {r.n_min_total} ou moins de "
                                            f"{r.marches_min} marchés)", "loi": loi}
    post = a_posteriori(groupes.get(cible, np.asarray([])), loi)
    borne = post["moyenne"] - r.z * post["ecart_type"]
    out = {"loi": loi, "posteriori": post, "borne_basse": borne, "z": r.z}
    if borne <= 0:
        return {**out, "accepte": False,
                "raison": f"espérance a posteriori non démontrée : {post['moyenne']:.4f} − {r.z:.2f} × "
                          f"{post['ecart_type']:.4f} ≤ 0"}
    return {**out, "accepte": True, "raison": f"espérance a posteriori démontrée : borne basse {borne:.4f} > 0"}
