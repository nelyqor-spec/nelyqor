"""QUANT : transforme signaux + contexte en intentions. Ne signe rien, ne contourne pas GUARDIAN.

Pour chaque marché éligible : attendre est l'option par défaut. Un achat n'est proposé que si
l'avantage net estimé (après frais, spread, probabilité de non-exécution) reste positif avec marge.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Any

import numpy as np
import pandas as pd

from ..core.config import HardLimits
from ..core.num import ZERO, D
from ..features import indicators as ind
from ..market_data.models import MarketInfo
from ..market_data.universe import MarketState, spread_bps
from ..models.regime import Regime, classify_regime
from ..strategies.base import Strategy
from .actions import best_action, compare_entry
from .profils import Profil
from .risk import (
    RiskInputs,
    normalize_liquidity,
    normalize_volatility,
    position_cap,
    risk_score,
)
from .sizing import min_achat_protegeable, size_buy


@dataclass
class Proposal:
    market: str
    action: str  # acheter | vendre | reduire | attendre | conserver
    strategy: str
    amount_quote: Decimal = ZERO
    amount_base: Decimal = ZERO
    order_type: str = "market"
    limit_price: Decimal | None = None
    post_only: bool = False
    risk: float = 0.0
    confidence: float = 0.0
    edge: float = 0.0
    reasons: list[str] = field(default_factory=list)
    details: dict[str, Any] = field(default_factory=dict)


@dataclass
class HeldPosition:
    market: str
    qty: Decimal
    avg_cost: Decimal
    entry_ts: int
    strategy: str
    stop: Decimal
    bars_held: int = 0


def nets_cycle(df: pd.DataFrame, sig: Any, regles: Any | None = None, fin: int | None = None) -> np.ndarray:
    """PATCH 15 (contre-expertise) : UNIQUE méthode d'estimation des issues passées d'une règle — cycles complets
    (`cycle.simuler`) avec les règles du moteur. Remplace `forward_outcomes` / `expected_edge` (détention fixe), supprimés :
    deux méthodes contradictoires ne coexistent plus."""
    from ..strategies.cycle import Regles, simuler

    return np.asarray([p["net"] for p in simuler(df, sig, regles or Regles(), fin=len(df) - 1 if fin is None else fin)],
                      dtype=float)


# PATCH 2 — poids des scénarios de krach (défaut démontré par le rejeu sur 30 jours réels, 12 marchés, 44 141 fenêtres
# de 24 h) : chaque scénario de stress pesait autant qu'UNE observation historique, soit 1/(n+2) ≈ 4,3 % pour n = 21,
# alors que la fréquence mesurée d'une baisse de 35 % en 24 h est 0,054 % et celle d'une baisse de 10 % de 1,19 %.
# L'espérance devenait négative dès que le gain moyen réel était inférieur à ≈ 5 % par transaction : aucune
# opportunité raisonnable ne pouvait passer. Règle retenue, PESSIMISTE et sans double compte : la queue des scénarios
# reçoit AU MOINS la probabilité cible de chaque krach (deux fois la fréquence mesurée pour −35 %, la fréquence mesurée
# pour −10 %) ; seule la part MANQUANTE dans l'historique de la stratégie est ajoutée comme scénario de stress.
STRESS_SCENARIOS = ((-0.35, 0.0011), (-0.10, 0.012))  # (rendement, probabilité cible)


def weighted_cvar(losses: np.ndarray, weights: np.ndarray, alpha: float = 0.95) -> float:
    """Perte moyenne dans la queue de masse (1 − alpha), pondérée par la probabilité de chaque scénario."""
    order = np.argsort(losses)[::-1]
    tail, acc, tot = 1 - alpha, 0.0, 0.0
    for i in order:
        w = min(float(weights[i]), tail - acc)
        if w <= 0:
            break
        tot += w * float(losses[i])
        acc += w
    return tot / acc if acc > 0 else 0.0


def choose_fraction(outcomes_net: np.ndarray, cap_frac: float, lam: float = 0.1, gamma: float = 0.5,
                    uncertainty: float = 0.0, kelly_fraction: float = 0.25, shrink_k: float = 30.0,
                    grid: tuple[float, ...] = (0.0, 0.1, 0.25, 0.5, 0.75, 1.0)) -> dict[str, float]:
    """Fraction de l'equity à engager (0 = rester en euros).
    - Scénarios = issues passées NETTES de coûts, moyenne rétrécie vers 0 (n/(n+k)), PLUS des scénarios de krach
      pondérés par une probabilité explicite (STRESS_SCENARIOS) ; les issues historiques se partagent le reste.
    - J(f) = E_w[log(1 + f r)] - lambda * CVaR95_w(-f r) - gamma * incertitude * f ; J(0) = 0 (euros).
    - Kelly fractionné borné sur l'espérance pondérée ; on retient min(argmax J, Kelly, plafond).
    Aucune probabilité de succès n'est produite ni affichée."""
    from .risk import fractional_kelly

    n = len(outcomes_net)
    if n < 20 or cap_frac <= 0:
        return {"f": 0.0, "f_J": 0.0, "f_kelly": 0.0, "J": 0.0, "n": float(n), "mean_shrunk": 0.0,
                "kelly_plein": 0.0}
    scen, w, mu = _scenarios_ponderes(outcomes_net, shrink_k)
    best_f, best_j = 0.0, 0.0
    for g in grid:
        f = g * cap_frac
        if f <= 0:
            continue
        j = _j_fraction(scen, w, mu, f, lam, gamma, uncertainty)
        if j > best_j:
            best_f, best_j = f, j
    m_w = float(np.sum(w * scen))
    v_w = float(np.sum(w * (scen - m_w) ** 2)) * n / max(1, n - 1)
    f_k = fractional_kelly(m_w, v_w, kelly_fraction, cap_frac)
    return {"f": float(min(best_f, f_k)), "f_J": best_f, "f_kelly": f_k, "J": best_j, "n": float(n),
            "mean_shrunk": m_w, "kelly_plein": (m_w / v_w) if v_w > 0 and m_w > 0 else 0.0}


def _scenarios_ponderes(outcomes_net: np.ndarray, shrink_k: float = 30.0) -> tuple[np.ndarray, np.ndarray, float]:
    """Scénarios de `choose_fraction` : issues passées (espérance rétrécie n/(n+k)) + krachs pondérés."""
    n = len(outcomes_net)
    mu = float(np.mean(outcomes_net))
    hist = (outcomes_net - mu) + mu * (n / (n + shrink_k))  # même dispersion, espérance rétrécie
    extra = [(r, max(0.0, p - float(np.mean(outcomes_net <= r)))) for r, p in STRESS_SCENARIOS]
    p_stress = sum(p for _, p in extra)
    scen = np.concatenate([hist, [r for r, _ in extra]])
    w = np.concatenate([np.full(n, (1 - p_stress) / n), [p for _, p in extra]])
    return scen, w, mu


def _j_fraction(scen: np.ndarray, w: np.ndarray, mu: float, f: float, lam: float, gamma: float,
                uncertainty: float) -> float:
    """J(f) = E_w[log(1 + f r)] − λ CVaR95_w(−f r) − γ × incertitude × |moyenne| × f ; −inf si ruine possible.
    PATCH 2 — unités : `uncertainty` est RELATIVE (erreur type / |moyenne|) ; la pénalité est un rendement."""
    rp = f * scen
    if np.any(1 + rp <= 0):
        return float("-inf")
    return float(np.sum(w * np.log1p(rp)) - lam * weighted_cvar(-rp, w) - gamma * uncertainty * abs(mu) * f)


def budget_risque_arrondi(outcomes_net: np.ndarray, equity: Decimal, plafond_eur: Decimal, lam: float = 0.1,
                          gamma: float = 0.5, uncertainty: float = 0.0, shrink_k: float = 30.0) -> Decimal:
    """PATCH 19 (P0) — BUDGET DE RISQUE d'un arrondi au minimum (Bitvavo ou protégeable) : montant maximal tel que
    1. le montant reste sous le plafond de risque (score de risque, règle des 45/100, confiance) ;
    2. la fraction engagée reste au plus la MOITIÉ du Kelly plein (au-delà : sur-pari, croissance attendue dégradée) ;
    3. l'objectif J (log-croissance − CVaR − incertitude) reste STRICTEMENT positif : rester en euros ne doit pas être
       préférable au montant arrondi.
    Un minimum au-dessus de ce budget = achat REFUSÉ (jamais porté au minimum). Renvoie 0 si aucun montant ne convient."""
    n = len(outcomes_net)
    if n < 20 or equity <= 0 or plafond_eur <= 0:
        return ZERO
    scen, w, mu = _scenarios_ponderes(np.asarray(outcomes_net, dtype=float), shrink_k)
    m_w = float(np.sum(w * scen))
    v_w = float(np.sum(w * (scen - m_w) ** 2)) * n / max(1, n - 1)
    if m_w <= 0 or v_w <= 0:
        return ZERO
    f_max = min(float(plafond_eur / equity), 0.5 * m_w / v_w)
    # J est concave en f : on cherche la plus grande fraction ≤ f_max où J > 0 (dichotomie)
    if _j_fraction(scen, w, mu, f_max, lam, gamma, uncertainty) > 0:
        f_ok = f_max
    else:
        lo, hi = 0.0, f_max
        for _ in range(40):
            mid = (lo + hi) / 2
            if _j_fraction(scen, w, mu, mid, lam, gamma, uncertainty) > 0:
                lo = mid
            else:
                hi = mid
        f_ok = lo
    return (equity * D(str(round(f_ok, 8)))).quantize(D("0.01"), rounding="ROUND_DOWN")


def objectifs_prix(net: np.ndarray, last: float, cout_rt: float = 0.0) -> dict[str, Any] | None:
    """PATCH 3 — objectifs et potentiel APRÈS FRAIS tirés des issues passées de la même stratégie sur la même crypto :
    pessimiste (10e centile), médian, favorable (75e centile), en rendement net et en prix. Constat statistique, pas
    une promesse ; n'intervient dans aucune règle d'achat.
    PATCH 19 — défaut corrigé : les rendements sont NETS (frais, écart et glissement des deux ordres déduits) ; le prix
    correspondant était calculé comme s'ils étaient bruts (dernier × (1 + net)), puis l'application déduisait encore
    les frais de vente : l'objectif affiché était sous-estimé d'environ un coût aller-retour (cas BCH : +0,10 % affiché).
    Prix du marché pour lequel le résultat NET vaut q : dernier × (1 + q) × (1 + coût aller-retour)."""
    if len(net) < 10 or last <= 0:
        return None
    q10, q50, q75 = (float(np.quantile(net, q)) for q in (0.10, 0.50, 0.75))
    k = 1 + max(0.0, cout_rt)
    return {"n": int(len(net)), "pessimiste": round(q10, 5), "median": round(q50, 5), "favorable": round(q75, 5),
            "prix_pessimiste": round(last * (1 + q10) * k, 8), "prix_median": round(last * (1 + q50) * k, 8),
            "prix_favorable": round(last * (1 + q75) * k, 8), "part_gagnante": round(float(np.mean(net > 0)), 3),
            "formule": 2, "cout_aller_retour": round(cout_rt, 6),
            "note": "issues nettes de frais des cycles complets passés (entrée, stop, invalidation, durée)"}


def perte_au_stop(prix_achat: float, stop: float, cout_ordre: float, frais: float) -> float:
    """PATCH 19 — part du montant engagé perdue si le stop est exécuté : achat à prix × (1 + coût) avec frais, revente
    au stop × (1 − coût) avec frais (pas de saut de prix supposé : estimation, pas une garantie)."""
    if prix_achat <= 0:
        return 1.0
    return 1 - stop * (1 - cout_ordre) * (1 - frais) / (prix_achat * (1 + cout_ordre) * (1 + frais))


def correlation_haircut(rets: pd.Series, held_returns: dict[str, Any] | None, window: int = 500) -> tuple[float, float]:
    """Réduction de taille si le candidat est fortement corrélé à des positions déjà détenues.
    Renvoie (facteur multiplicatif dans [0.5, 1], corrélation max)."""
    if not held_returns:
        return 1.0, 0.0
    cmax = 0.0
    a = rets.tail(window)
    for r in held_returns.values():
        b = r.reindex(a.index)
        ok = a.notna() & b.notna()
        if ok.sum() > 50:
            cmax = max(cmax, float(np.corrcoef(a[ok], b[ok])[0, 1]))
    return (1.0 if cmax <= 0.5 else max(0.5, 1 - (cmax - 0.5))), cmax


def cout_aller_retour(r: Any) -> float:
    """Mouvement brut minimal pour un résultat net nul avec les règles d'exécution `r` (cycle.Regles) : achat au prix
    × (1 + demi-écart + glissement) et frais, revente au prix × (1 − demi-écart − glissement) et frais — exactement la
    formule de cycle.simuler."""
    c = r.demi_ecart + r.glissement
    return float((1 + c) * (1 + r.frais) / ((1 - c) * (1 - r.frais)) - 1)


def rang_opportunite(p: Proposal) -> tuple[float, float, float]:
    """Clé de classement des opportunités d'un même cycle (PATCH 16) : borne basse prudente de l'espérance nette du cycle
    complet (rendement par position, coûts déduits), puis statistique t. Plus grand = meilleur."""
    t = p.details.get("t_statistique")
    # PATCH 25 : une position EXPÉRIMENTALE passe toujours après les opportunités validées par la garde principale
    principal = 0.0 if p.details.get("experimental") else 1.0
    return (principal, float(p.edge), float(t) if t is not None else float("-inf"))


BARRES_SIGNAL = 1500
# PATCH 29 — signal obsolète : l'espérance de la garde est estimée sur des cycles ENTRÉS à l'apparition du signal
# (`cycle.simuler` n'achète qu'une fois par épisode, à la bougie qui suit son apparition). Un signal resté vrai plus de
# AGE_MAX_SIGNAL bougies n'est plus l'opportunité mesurée : l'achat serait tardif. Protection seulement (refus).
AGE_MAX_SIGNAL = 3


def age_signal(entree: Any) -> int:
    """Nombre de bougies consécutives, jusqu'à la dernière, où le signal d'entrée est vrai (1 = apparu à la dernière)."""
    e = np.asarray(entree, dtype=bool)
    if not len(e) or not e[-1]:
        return 0
    faux = np.flatnonzero(~e)
    return int(len(e) - 1 - faux[-1]) if len(faux) else int(len(e))


class DecisionEngine:
    def __init__(self, strategies: list[Strategy], limits: HardLimits, fee_taker: Decimal, fee_maker: Decimal,
                 risk_weights: dict[str, float] | None = None, uncertainty_k: float = 2.0) -> None:
        self.strategies = strategies
        self.limits = limits
        self.fee_taker, self.fee_maker = fee_taker, fee_maker
        self.risk_weights = risk_weights
        self.k = uncertainty_k
        self._cycles: dict[tuple[str, str, int, float], list[dict[str, Any]]] = {}   # PATCH 15 : 1 calcul par bougie
        # PATCH 23 (refonte) : signaux de la série de DÉCISION, recalculés seulement quand elle change (nouvelle bougie)
        self._signaux: dict[tuple[str, str], tuple[tuple[int, int, float], Any]] = {}
        # PATCH 27 : règle de sortie des stratégies expérimentales (MS), fournie par le moteur ; None = aucune
        self.sortie_experimentale: Any = None

    def signaux(self, marche: str, s: Strategy, df: pd.DataFrame) -> Any:
        """Signaux de `s` sur `df`, mis en cache tant que la série ne change pas (même dernière bougie, même longueur,
        même clôture) : la décision à la minute ne recalcule rien entre deux bougies courtes."""
        cle = (int(df.index[-1]) if len(df.index) else 0, len(df), float(df["close"].iloc[-1]) if len(df) else 0.0)
        c = self._signaux.get((marche, s.name))
        if c is not None and c[0] == cle:
            return c[1]
        sig = s.signals(df)
        self._signaux[(marche, s.name)] = (cle, sig)
        return sig

    def evaluate_entry(self, m: MarketInfo, st: MarketState, df: pd.DataFrame, equity: Decimal,
                       available: Decimal, exposure: Decimal, held: HeldPosition | None,
                       depth_quote: Decimal, held_returns: dict[str, Any] | None = None,
                       profil: Profil | None = None, filtres: set[str] | None = None,
                       seuil_t: float | None = None, dernier_achat: dict[str, Any] | None = None,
                       df_signal: pd.DataFrame | None = None, risque_auto: bool = False,
                       experimental: Any | None = None, exploration: Any | None = None) -> list[Proposal]:
        """PATCH 25 — `risque_auto` (simulation seulement, remplace les profils) : taille et prise de risque déterminées
        pour CHAQUE opportunité par `risque_auto.profil_pour` (risque mesuré, solidité statistique, rendement attendu
        après frais), dans l'enveloppe Prudent -> Équilibré ; exigence statistique inchangée (k = max(2, seuil corrigé)).
        `profil` (ancien paramètre, conservé pour le laboratoire et la compatibilité) : sélectivité et taille des NOUVELLES entrées (backend/portfolio/profils.py).
        None = paramètres d'origine (identiques au profil « equilibre »). Les sorties ne dépendent jamais du profil.
        `filtres` (simulation seulement) : filtres des piliers VALIDÉS par le laboratoire et activés par le propriétaire ;
        ils ne peuvent que refuser une entrée (backend/analyse/filtres.py).
        PATCH 15 : espérance estimée sur le CYCLE COMPLET réellement exécuté (backend/strategies/cycle.py : entrée,
        stop, invalidation, durée maximale, renouvellement, coûts) ; seuil statistique = max(profil, `seuil_t` corrigé
        des tests multiples du cycle de décision). Aucun profil ne peut abaisser ce seuil : le profil ne règle que la
        taille et la prise de risque dans les bornes.
        PATCH 23 (refonte) — `df_signal` : série horaire GLISSANTE se terminant à la dernière bougie courte clôturée
        (backend/market_data/glissantes.py). Le SIGNAL, le prix, l'ATR, le stop et le régime y sont lus : la décision
        ne dépend plus de la clôture de l'heure pleine. La GARDE statistique (cycles complets passés, espérance, t ≥
        seuil corrigé) reste estimée sur l'historique horaire clôturé (`df`, 3000 bougies), inchangée. None = ancien
        comportement (tout sur `df`).
        PATCH 25 — `experimental` (`experimental.ContexteExperimental`, simulation seulement, None par défaut) : un signal
        refusé UNIQUEMENT par la garde statistique (moins de 20 cycles ou t sous le seuil) peut devenir une PETITE
        position expérimentale si l'espérance a posteriori mutualisée est positive avec probabilité ≥ 80 %. Tous les
        autres refus (renouvellement, filtres, position existante, stop, perte, Guardian) restent appliqués.
        PATCH 29 — `exploration` (`exploration.ContexteExploration`, simulation seulement, None par défaut) : un signal
        refusé UNIQUEMENT parce que t est sous le seuil (au moins 20 cycles, espérance nette positive) peut devenir une
        position d'exploration de 5 à 10 € (budget 50 €, 3 positions). Un signal resté vrai plus de AGE_MAX_SIGNAL
        bougies est refusé (« signal obsolète »), pour toutes les voies d'achat."""
        from ..strategies.cycle import Regles, estimer, simuler
        from ..strategies.cycle import horizon as horizon_de

        out: list[Proposal] = []
        from . import risque_auto as RA

        if risque_auto:
            profil = None
        k = max(RA.K_MIN if risque_auto else profil.incertitude_k if profil is not None else self.k, seuil_t or 0.0)
        if len(df) < 250:
            return [Proposal(m.market, "attendre", "-", reasons=["historique insuffisant (<250 bougies)"])]
        # PATCH 23 (refonte) : signal lu sur les BARRES_SIGNAL dernières bougies de la série glissante (fenêtres les plus
        # longues des stratégies actives : moyenne exponentielle 200, quantiles glissants 1000 -> valeur de la dernière
        # bougie identique à celle calculée sur 3000 bougies, pour 2 fois moins de calcul)
        dfs = df_signal.iloc[-BARRES_SIGNAL:] if df_signal is not None and len(df_signal) >= 250 else df
        c = dfs["close"].to_numpy(dtype=float)
        reg = classify_regime(dfs)[-1]
        daily_vol = float(np.nanstd(np.diff(np.log(c[-24 * 14:]))) * np.sqrt(24))
        rets = df["close"].pct_change()
        corr_factor, corr_max = correlation_haircut(rets, held_returns)
        spread = spread_bps(st.best_bid, st.best_ask)
        spread_frac = (spread or D(100)) / D(10000)
        regles = Regles(frais=float(self.fee_taker), demi_ecart=float(spread_frac) / 2)
        # PATCH 16 (P0) : coût aller-retour EXACT, identique à celui déduit des cycles (cycle.simuler) : frais taker à
        # l'achat et à la vente, demi-écart ET glissement à CHAQUE ordre (avant : un seul demi-écart, aucun glissement)
        rt_cost = cout_aller_retour(regles)
        profil_base = profil
        for s in self.strategies:
            profil = profil_base       # PATCH 25 : paramètres automatiques recalculés pour CHAQUE opportunité
            sig = self.signaux(m.market, s, dfs)
            if not sig.entry[-1]:
                continue
            sig_h = sig if dfs is df else None   # signaux de l'historique horaire, calculés seulement si nécessaires
            cle = (m.market, s.name, int(df.index[-1]) if len(df.index) else 0, round(float(spread_frac), 5))
            cycles = self._cycles.get(cle)
            if cycles is None:
                # cycles TERMINÉS du passé (le signal en cours est exclu : son issue est inconnue)
                sig_h = sig_h if sig_h is not None else s.signals(df)
                cycles = simuler(df, sig_h, regles, fin=len(df) - 1)
                self._cycles = {kk: vv for kk, vv in self._cycles.items() if kk[:2] != cle[:2]}
                self._cycles[cle] = cycles
            net = np.asarray([x["net"] for x in cycles], dtype=float)   # coûts complets déjà déduits
            n = len(net)
            mean = float(np.mean(net)) if n else 0.0
            sd = float(np.std(net, ddof=1)) if n > 1 else 1.0
            se = sd / np.sqrt(max(n, 1))
            edge_low = mean - k * se  # borne basse prudente de l'espérance nette
            uncertainty = float(np.clip(se / max(abs(mean), 1e-4), 0, 1)) if n >= 5 else 1.0
            objectifs = objectifs_prix(net, float(c[-1]), rt_cost)
            if objectifs:
                objectifs["note"] = "issues nettes de frais des cycles complets passés (entrée, stop, invalidation, durée)"
            est = estimer(net, k)
            duree_med = float(np.median([x["barres"] for x in cycles])) if cycles else None
            ri = RiskInputs(volatility=normalize_volatility(daily_vol),
                            liquidity=normalize_liquidity(float(depth_quote), float(available) * 0.3 or 1.0),
                            bearish=1.0 if reg == Regime.BEARISH.value else (0.5 if reg == Regime.VOLATILE.value else 0.0),
                            anomaly=float(st.anomaly_score), uncertainty=uncertainty)
            rs = risk_score(ri, self.risk_weights)
            conf = float(100 * np.clip(sig.strength[-1], 0, 1) * (1 - uncertainty * 0.5))
            p = Proposal(m.market, "attendre", s.name, risk=rs, confidence=conf, edge=edge_low,
                         details={"regime": str(reg), "esperance_nette": mean, "ecart_type": sd,
                                  "n_signaux_independants": n, "cout_aller_retour": rt_cost,
                                  "spread_bps": float(spread) if spread is not None else None,
                                  "correlation_max_positions": corr_max, "label": "estimation non calibrée",
                                  "profil": RA.NOM if risque_auto else profil.nom if profil is not None else None,
                                  "objectifs": objectifs,
                                  "methode": "cycle complet (PATCH 15)", "seuil_t": round(k, 3),
                                  "t_statistique": round(est["t"], 3) if est["t"] is not None else None,
                                  "horizon": horizon_de(duree_med, 3_600_000), "duree_mediane_barres": duree_med,
                                  "sorties_passees": dict(pd.Series([x["raison"] for x in cycles]).value_counts())
                                  if cycles else {}})
            ts_achat = ((dernier_achat or {}).get("par_strategie") or {}).get(s.name)
            if ts_achat is None and dernier_achat and dernier_achat.get("strategie") == s.name:
                ts_achat = dernier_achat.get("ts")        # format PATCH 15 (une seule stratégie mémorisée)
            if ts_achat is not None and len(dfs.index):
                # PATCH 15 — renouvellement : la persistance du signal qui a déclenché le dernier achat ne suffit pas ;
                # il faut que la configuration soit redevenue FAUSSE sur une bougie clôturée après cet achat (aucun délai
                # arbitraire : un nouveau signal indépendant peut être pris immédiatement)
                apres = np.asarray(dfs.index, dtype="int64") + 3_600_000 > int(ts_achat or 0)
                if not bool((~sig.entry[apres]).any()):
                    p.reasons.append("configuration non renouvelée depuis le dernier achat de cette stratégie : rachat refusé")
                    out.append(p)
                    continue
            age = age_signal(sig.entry)
            p.details["age_signal_barres"] = age
            if age > AGE_MAX_SIGNAL:
                p.reasons.append(f"signal obsolète : vrai depuis {age} bougies (> {AGE_MAX_SIGNAL}) ; l'espérance mesurée "
                                 "porte sur une entrée à son apparition : achat trop tardif refusé")
                out.append(p)
                continue
            if n < 20:
                p.reasons.append(f"seulement {n} cycles complets passés (< 20) : pas d'estimation fiable")
                if experimental is not None:
                    self._tenter_experimental(p, m, st, dfs, c, n, mean, spread_frac, regles, equity, held, filtres,
                                              sig, experimental)
                out.append(p)
                continue
            # PATCH 15 : une espérance NÉGATIVE ou NON DÉMONTRÉE (t sous le seuil corrigé) est toujours refusée, quel que
            # soit le profil (plus de « taille réduite » sur un avantage incertain : ce serait abaisser l'exigence)
            t_stat = est["t"] or 0.0
            if mean <= 0:
                p.reasons.append(f"espérance nette du cycle complet négative ou nulle ({mean:.4f}) après frais : refusé")
                out.append(p)
                continue
            if t_stat < k:
                p.reasons.append(f"avantage net non démontré : t = {t_stat:.2f} < seuil {k:.2f} (corrigé des tests multiples)")
                if experimental is not None:
                    self._tenter_experimental(p, m, st, dfs, c, n, mean, spread_frac, regles, equity, held, filtres,
                                              sig, experimental)
                if exploration is not None and p.action != "acheter":
                    self._tenter_exploration(p, m, st, dfs, c, n, mean, t_stat, k, spread_frac, regles, equity,
                                             available, held, filtres, sig, exploration)
                out.append(p)
                continue
            echelle = 1.0
            if risque_auto:
                # PATCH 25 : paramètres de CETTE opportunité (risque mesuré, solidité, rendement après frais)
                ev = RA.Evaluation(risque=rs, t=est["t"], seuil_t=k, esperance_nette=mean, cout_aller_retour=rt_cost)
                profil = RA.profil_pour(ev)
                echelle = RA.facteur_rendement(ev)
                p.details["profil"] = RA.NOM
                p.details["risque_automatique"] = RA.details(ev, profil)
            # profils Équilibré à Agressif : prise de risque (½ Kelly si le risque est élevé mais l'espérance DÉMONTRÉE
            # positive), jamais l'exigence statistique
            actif = profil is not None and profil.t_min_reduit is not None
            if profil is not None and profil.refuse_baissier and reg == Regime.BEARISH.value:
                p.reasons.append(f"profil {profil.libelle} : entrée refusée en régime baissier")
                out.append(p)
                continue
            if profil is not None and rs > profil.risque_max:
                p.reasons.append(f"profil {profil.libelle} : risque {rs:.0f}/100 > {profil.risque_max:.0f} : entrée refusée")
                out.append(p)
                continue
            if filtres:
                from ..analyse.filtres import refus

                bloques = refus(filtres, dfs, sig, regles)
                if bloques:
                    p.reasons.append(f"filtre validé {', '.join(bloques)} : entrée refusée")
                    out.append(p)
                    continue
            if held is not None:
                losing = st.last_price is not None and st.last_price < held.avg_cost
                if losing:
                    p.reasons.append("renforcement d'une position perdante : refusé sans thèse indépendante validée")
                    out.append(p)
                    continue
            base = profil.plafond_base if profil is not None else D("0.5")
            cap_eur = position_cap(equity, rs, conf, base_fraction=base)
            cap_frac = float(cap_eur / equity) if equity > 0 else 0.0
            if profil is not None:
                ch = choose_fraction(net, cap_frac, lam=profil.lambda_cvar, gamma=profil.gamma_incertitude,
                                     uncertainty=uncertainty, kelly_fraction=profil.kelly_fraction)
            else:
                ch = choose_fraction(net, cap_frac, uncertainty=uncertainty)
            f = ch["f"] * corr_factor * echelle
            if actif and f <= 0 and ch["mean_shrunk"] > 0 and ch["f_kelly"] > 0:
                # PATCH 4 : risque élevé mais espérance pondérée (krachs compris) POSITIVE -> montant réduit de moitié
                # sur la base de Kelly fractionné, au lieu d'un refus ; plafonds, stop et perte de stress inchangés
                f = 0.5 * min(ch["f_kelly"], cap_frac) * corr_factor * echelle
                p.reasons.append("risque élevé mais espérance positive : montant réduit (½ Kelly fractionné)")
            p.details.update({"fraction_J": ch["f_J"], "fraction_kelly": ch["f_kelly"], "J": ch["J"],
                              "facteur_correlation": corr_factor, "fraction_retenue": f})
            if f <= 0:
                p.reasons.append("l'objectif log-croissance/CVaR préfère rester en euros (J(f) <= 0)")
                out.append(p)
                continue
            atr_v = float(ind.atr(dfs["high"].to_numpy(float), dfs["low"].to_numpy(float), c)[-1])
            stress = D(str(min(0.5, 3 * atr_v / c[-1] + 0.1)))
            # PATCH 6 : le stop visé est connu AVANT le dimensionnement -> montant minimal permettant de le poser
            stop_vise = float(c[-1] - 2.5 * atr_v)
            prix_ref = max(st.best_ask or ZERO, st.last_price or ZERO, D(str(c[-1])))
            min_prot = (min_achat_protegeable(m, prix_ref, D(str(stop_vise)), glissement=spread_frac + D("0.005"))
                        if stop_vise > 0 else None)
            p.details["minimum_protegeable"] = float(min_prot) if min_prot is not None else None
            # PATCH 16 : l'arrondi au minimum ne sert qu'à OUVRIR une position ; jamais à renforcer une position existante
            arrondi = bool(profil is not None and profil.arrondi_minimum and held is None)
            # PATCH 19 (P0) : l'arrondi au minimum ne peut plus dépasser le budget de risque (plafond de risque, ½ Kelly
            # plein, objectif J > 0) ; avant, seuls les plafonds « durs » étaient vérifiés (cas BCH : 3,20 € → 5,46 €)
            budget = (budget_risque_arrondi(net, equity, cap_eur, lam=profil.lambda_cvar, gamma=profil.gamma_incertitude,
                                            uncertainty=uncertainty) if arrondi and profil is not None else None)
            p.details["budget_risque_arrondi"] = float(budget) if budget is not None else None
            sz = size_buy(equity=equity, available_quote=available, current_exposure=exposure,
                          position_value=(held.qty * (st.last_price or ZERO)) if held else ZERO, risk=rs,
                          confidence=conf, limits=self.limits, market=m, fee_rate=self.fee_taker,
                          depth_quote=depth_quote, stress_loss_frac=stress,
                          max_stress_loss_eur=equity * (profil.perte_stress_max if profil is not None else D("0.05")),
                          optimizer_target=equity * D(str(round(f, 6))),
                          reserve_fraction=profil.reserve if profil is not None else None,
                          cap_base_fraction=base,
                          exposure_fraction=profil.exposition_max if profil is not None else None,
                          round_up_to_min=arrondi,
                          min_protegeable=min_prot, budget_arrondi=budget)
            p.reasons += sz.reasons
            p.details["contrainte_liante"] = sz.binding
            p.details["montant_optimiseur"] = round(float(equity) * f, 2)
            if sz.amount_quote <= 0:
                out.append(p)
                continue
            # PATCH 19 (P0) — revérification FINALE après tout ajustement du montant (arrondi au minimum compris) :
            # perte au stop visé, frais d'achat et de vente, demi-écart et glissement des deux ordres inclus, comparée au
            # budget de perte du profil (perte de stress maximale). Aucun ajustement ne peut le dépasser silencieusement.
            g = float(spread_frac) / 2 + regles.glissement
            perte_frac = perte_au_stop(float(prix_ref), stop_vise, g, float(self.fee_taker))
            perte_eur = float(sz.amount_quote) * perte_frac
            budget_perte = float(equity * (profil.perte_stress_max if profil is not None else D("0.05")))
            p.details.update({"prix_reference_achat": float(prix_ref), "perte_estimee_au_stop": round(perte_frac, 6),
                              "perte_estimee_au_stop_eur": round(perte_eur, 4), "budget_perte_eur": round(budget_perte, 4)})
            if stop_vise <= 0 or stop_vise >= float(prix_ref):
                p.reasons.append(f"stop visé {stop_vise:.8g} non situé sous le prix d'entrée {float(prix_ref):.8g} : "
                                 "achat refusé")
                out.append(p)
                continue
            if perte_eur > budget_perte:
                p.reasons.append(f"perte estimée au stop {perte_eur:.2f} € (frais et glissement compris) > budget de "
                                 f"perte {budget_perte:.2f} € : achat refusé")
                out.append(p)
                continue
            # Comparaison systématique : marché / limité / attendre / rester en euros (espérances nettes historiques)
            sig_h = sig_h if sig_h is not None else s.signals(df)
            acts = compare_entry(df, sig_h, replace(regles, frais_maker=float(self.fee_maker)), fin=len(df) - 1)
            # PATCH 4 : coefficient de prudence du comparateur = celui du profil (taille pleine : k ; taille réduite :
            # seuil t_min_reduit) ; profil None (réel) : 2, inchangé
            k_cmp = k   # PATCH 15 : même exigence que l'entrée
            choice = best_action([a for a in acts if a.action != "acheter_limite" or m.supports("limit")], k=k_cmp)
            p.details["comparaison_actions"] = {a.action: {"esperance": a.esperance, "borne_basse": a.borne_basse,
                                                           **a.details} for a in acts}
            if choice.action.startswith("attendre"):
                p.reasons.append(f"comparateur : {choice.action} (meilleure borne basse)")
                out.append(p)
                continue
            p.action, p.amount_quote = "acheter", sz.amount_quote
            p.details["stop"] = stop_vise
            q = est.get("quantiles") or {}
            gagnants = net[net > 0]
            p.details["these"] = {   # PATCH 15 : thèse ENREGISTRÉE avant l'achat (prévision, pas une promesse)
                "marche": m.market, "strategie": s.name, "horizon": p.details["horizon"], "prix_entree_vise": float(c[-1]),
                "raisons": list(p.reasons), "objectif_prix": round(float(c[-1]) * (1 + float(np.median(gagnants))), 10)
                if len(gagnants) else None,
                "duree_estimee_h": duree_med, "esperance_nette": mean, "incertitude_erreur_type": est["erreur_type"],
                "t_statistique": est["t"], "n_cycles_passes": n, "part_gagnante_passee": float(np.mean(net > 0)),
                "scenario_defavorable": q.get(10), "scenario_median": q.get(50), "scenario_favorable": q.get(90),
                "invalidation_prix": stop_vise, "frais_previsionnels": rt_cost,
                "conditions_sortie": ["stop à 2,5 ATR (prix d'invalidation)",
                                      "signal de sortie de la stratégie après 3 bougies (thèse invalidée)",
                                      f"durée maximale de {sig.max_bars} bougies"],
                "statut": "estimation non calibrée : distribution des cycles passés de la même stratégie sur ce marché"}
            if choice.action == "acheter_limite" and st.best_bid:
                lim = min(st.best_bid, D(str(c[-1] * 0.999)))
                p.order_type, p.limit_price, p.post_only = "limit", m.round_price(lim), True
            out.append(p)
        if not out:
            out.append(Proposal(m.market, "attendre", "-", reasons=["aucun signal d'entrée"]))
        return out

    def _tenter_experimental(self, p: Proposal, m: MarketInfo, st: MarketState, dfs: pd.DataFrame, c: np.ndarray,
                             n: int, mean: float, spread_frac: Decimal, regles: Any, equity: Decimal,
                             held: HeldPosition | None, filtres: set[str] | None, sig: Any, ctx: Any) -> None:
        """PATCH 25 — mode expérimental (voir `experimental.py`). Transforme `p` en PETIT achat marqué expérimental, ou
        ajoute le motif du refus expérimental. N'abaisse jamais la garde du moteur principal : `p` garde ses motifs de
        refus statistique ; seuls la méthode et le montant diffèrent, et l'ordre suit le chemin ordinaire (Guardian)."""
        from . import experimental as EX

        if held is not None:
            p.reasons.append("mode expérimental : position déjà ouverte sur ce marché (aucun renforcement)")
            return
        if filtres:
            from ..analyse.filtres import refus

            bloques = refus(filtres, dfs, sig, regles)
            if bloques:
                p.reasons.append(f"mode expérimental : filtre validé {', '.join(bloques)} : entrée refusée")
                return
        ev = EX.evaluer(n, mean, ctx.loi_pour(p.strategy, m.market))
        if not ev["accepte"]:
            p.reasons.append(ev["raison"])
            return
        post = ev["posteriori"]
        atr_v = float(ind.atr(dfs["high"].to_numpy(float), dfs["low"].to_numpy(float), c)[-1])
        stop_vise = float(c[-1] - 2.5 * atr_v)
        prix_ref = max(st.best_ask or ZERO, st.last_price or ZERO, D(str(c[-1])))
        if not 0 < stop_vise < float(prix_ref):
            p.reasons.append("mode expérimental : stop non situé sous le prix d'entrée")
            return
        min_prot = min_achat_protegeable(m, prix_ref, D(str(stop_vise)), glissement=spread_frac + D("0.005"))
        if min_prot is None:
            p.reasons.append("mode expérimental : position minimale impossible à protéger par un stop")
            return
        minimum = max(m.min_order_quote, min_prot)
        g = float(spread_frac) / 2 + regles.glissement
        perte_frac = perte_au_stop(float(prix_ref), stop_vise, g, float(self.fee_taker))
        montant, motif = EX.montant(minimum, post["proba_positive"], equity, ctx.engage, ctx.positions, perte_frac)
        if motif:
            p.reasons.append(motif)
            return
        p.action, p.amount_quote, p.order_type = "acheter", montant, "market"
        p.reasons.append(ev["raison"] + f" : petite position expérimentale de {montant:.2f} €")
        p.details.update({
            "methode": EX.METHODE, "stop": stop_vise, "prix_reference_achat": float(prix_ref),
            "minimum_protegeable": float(min_prot), "perte_estimee_au_stop": round(perte_frac, 6),
            "perte_estimee_au_stop_eur": round(float(montant) * perte_frac, 4),
            "budget_perte_eur": round(float(equity * EX.REGLES.perte_max_fraction), 4),
            "experimental": {"proba_positive": round(post["proba_positive"], 4),
                             "esperance_posteriori": post["moyenne"], "ecart_type_posteriori": post["ecart_type"],
                             "poids_marche": round(post["poids_marche"], 4), "n_cycles_marche": n,
                             "esperance_marche": mean, "loi_commune": ev["loi"],
                             "refus_moteur_principal": list(p.reasons[:-1])},
            "these": {"marche": m.market, "strategie": p.strategy, "horizon": p.details.get("horizon"),
                      "prix_entree_vise": float(c[-1]), "esperance_nette": post["moyenne"],
                      "invalidation_prix": stop_vise, "frais_previsionnels": p.details.get("cout_aller_retour"),
                      "conditions_sortie": ["stop à 2,5 ATR (prix d'invalidation)",
                                            "signal de sortie de la stratégie après 3 bougies (thèse invalidée)",
                                            f"durée maximale de {sig.max_bars} bougies"],
                      "statut": "EXPÉRIMENTAL : avantage non démontré sur ce marché ; espérance a posteriori "
                                "mutualisée entre marchés (estimation, pas une promesse)"}})

    def _tenter_exploration(self, p: Proposal, m: MarketInfo, st: MarketState, dfs: pd.DataFrame, c: np.ndarray,
                            n: int, mean: float, t_stat: float, k: float, spread_frac: Decimal, regles: Any,
                            equity: Decimal, available: Decimal, held: HeldPosition | None, filtres: set[str] | None,
                            sig: Any, ctx: Any) -> None:
        """PATCH 29 — exploration contrôlée (voir `exploration.py`). Transforme `p` en position de 5 à 10 € marquée
        « exploration », ou ajoute le motif du refus. La garde principale n'est pas modifiée : `p` garde son motif de
        refus statistique ; l'ordre suit le chemin ordinaire (invariants, stop sous le marché, contrôles, Guardian)."""
        from . import exploration as XP

        if n < XP.REGLES.n_min or mean <= 0:   # défense en profondeur : seul le seuil t peut manquer
            return
        if held is not None:
            p.reasons.append("exploration : position déjà ouverte sur ce marché (aucun renforcement)")
            return
        if filtres:
            from ..analyse.filtres import refus

            bloques = refus(filtres, dfs, sig, regles)
            if bloques:
                p.reasons.append(f"exploration : filtre validé {', '.join(bloques)} : entrée refusée")
                return
        if float(spread_frac) > XP.REGLES.ecart_max:
            p.reasons.append(f"exploration : écart achat/vente {float(spread_frac):.2%} > {XP.REGLES.ecart_max:.1%}")
            return
        atr_v = float(ind.atr(dfs["high"].to_numpy(float), dfs["low"].to_numpy(float), c)[-1])
        stop_vise = float(c[-1] - 2.5 * atr_v)
        prix_ref = max(st.best_ask or ZERO, st.last_price or ZERO, D(str(c[-1])))
        if not 0 < stop_vise < float(prix_ref):
            p.reasons.append("exploration : stop non situé sous le prix d'entrée")
            return
        min_prot = min_achat_protegeable(m, prix_ref, D(str(stop_vise)), glissement=spread_frac + D("0.005"))
        if min_prot is None:
            p.reasons.append("exploration : position minimale impossible à protéger par un stop")
            return
        g = float(spread_frac) / 2 + regles.glissement
        perte_frac = perte_au_stop(float(prix_ref), stop_vise, g, float(self.fee_taker))
        montant, motif = XP.montant(max(m.min_order_quote, min_prot), equity, ctx, available, self.fee_taker,
                                    perte_frac)
        if motif:
            p.reasons.append(motif)
            return
        refus_principal = list(p.reasons)
        p.action, p.amount_quote, p.order_type = "acheter", montant, "market"
        p.reasons.append(f"exploration contrôlée : seuil statistique non atteint (t = {t_stat:.2f} < {k:.2f}) mais "
                         f"espérance passée positive sur {n} cycles : position d'exploration de {montant:.2f} €")
        p.details.update({
            "methode": XP.METHODE, "stop": stop_vise, "prix_reference_achat": float(prix_ref),
            "montant_eur": str(montant), "minimum_protegeable": float(min_prot),
            "perte_estimee_au_stop": round(perte_frac, 6),
            "perte_estimee_au_stop_eur": round(float(montant) * perte_frac, 4),
            "budget_perte_eur": round(float(equity * XP.REGLES.perte_max_fraction), 4),
            "experimental": {"type": "exploration", "n_cycles": n, "esperance_nette": mean, "t": round(t_stat, 3),
                             "seuil_t": round(k, 3), "refus_moteur_principal": refus_principal},
            "these": {"marche": m.market, "strategie": p.strategy, "horizon": p.details.get("horizon"),
                      "prix_entree_vise": float(c[-1]), "esperance_nette": mean, "invalidation_prix": stop_vise,
                      "frais_previsionnels": p.details.get("cout_aller_retour"),
                      "conditions_sortie": ["stop à 2,5 ATR (prix d'invalidation)",
                                            "signal de sortie de la stratégie après 3 bougies (thèse invalidée)",
                                            f"durée maximale de {sig.max_bars} bougies"],
                      "statut": "EXPLORATION : avantage NON démontré (t sous le seuil) ; position de mesure, pas une "
                                "promesse"}})

    def evaluate_exit(self, m: MarketInfo, st: MarketState, df: pd.DataFrame, pos: HeldPosition,
                      min_hold_bars: int = 3, df_signal: pd.DataFrame | None = None) -> Proposal:
        """PATCH 23 (refonte) : `df_signal` (série glissante) permet de lire l'invalidation de la thèse dès la clôture
        d'une bougie courte, sans attendre l'heure pleine. Stops et durée maximale inchangés."""
        strat = next((s for s in self.strategies if s.name == pos.strategy), None)
        price = st.best_bid or st.last_price
        if price is None:
            return Proposal(m.market, "conserver", pos.strategy, reasons=["prix indisponible : pas de décision"])
        value = pos.qty * price
        if value < m.min_order_quote or pos.qty < m.min_order_base:
            return Proposal(m.market, "conserver", pos.strategy, reasons=["poussière sous les minimums : invendable"])
        if price <= pos.stop:
            return Proposal(m.market, "vendre", pos.strategy, amount_base=m.round_amount(pos.qty),
                            reasons=[f"stop atteint ({pos.stop})"])
        if strat is None and self.sortie_experimentale is not None:
            try:
                motif = self.sortie_experimentale(m.market, pos)
            except Exception:  # noqa: BLE001 — en cas d'échec, la position garde son stop natif
                motif = None
            if motif:
                return Proposal(m.market, "vendre", pos.strategy, amount_base=m.round_amount(pos.qty),
                                reasons=[motif])
        if strat is not None and pos.bars_held >= min_hold_bars:
            dfs = df_signal.iloc[-BARRES_SIGNAL:] if df_signal is not None and len(df_signal) >= 250 else df
            sig = self.signaux(m.market, strat, dfs)
            if sig.exit[-1]:
                return Proposal(m.market, "vendre", pos.strategy, amount_base=m.round_amount(pos.qty),
                                reasons=["invalidation de la thèse"])
            if pos.bars_held >= sig.max_bars:
                return Proposal(m.market, "vendre", pos.strategy, amount_base=m.round_amount(pos.qty),
                                reasons=["durée maximale de la stratégie"])
        return Proposal(m.market, "conserver", pos.strategy, reasons=["thèse intacte"])
