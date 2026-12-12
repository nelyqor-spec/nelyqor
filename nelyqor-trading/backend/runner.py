"""Service moteur (QUANT + GUARDIAN + EXECUTION) : seul processus qui peut détenir les clés Bitvavo.

Boucle : commandes de contrôle (toujours en premier) -> marchés (10 min) -> tickers (5 s) -> reprise des
intentions ambiguës -> suivi des ordres -> protections natives -> bougies -> décisions (60 s) ->
réconciliation (réel, 5 min) -> instantané d'equity (1/min) -> heartbeat.

Deux exécuteurs coexistent : SIMULATION (papier, toujours actif, comparaison permanente) et RÉEL (créé si
des clés existent). Les entrées réelles exigent l'état REEL_AUTORISE ; la gestion des positions réelles
existantes (stops natifs, sorties) continue même si le réel est désactivé ou en pause.

Phase 5 — bases séparées (backend/storage/channels.py) : le moteur possède `engine.db` (volume réservé), LIT les
commandes de l'API dans `commandes.db` (lecture seule, contenu non fiable, prise dans son propre journal) et
PUBLIE une copie d'affichage dans `affichage.db`, qu'il ne relit jamais. Un achat RÉEL est dimensionné sur le
capital AUTHENTIFIÉ (soldes Bitvavo recoupés avec le journal : backend/accounting/authenticated.py).
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import os
import re
import time
from collections import deque
from decimal import Decimal
from pathlib import Path
from typing import Any

import pandas as pd

from .accounting.authenticated import AuthCapital, authenticate_capital, unavailable
from .accounting.ledger import ExternalFlow, Fill, Ledger
from .accounting.reconcile import reconcile
from .core.clock import Clock, new_id
from .core.config import HardLimits, Settings, load_strategy_params
from .core.depart import capital_initial as capital_depart
from .core.disk import CRITIQUE, OK, DiskThresholds, free_mb, inodes_exhausted, is_disk_full_error, next_level
from .core.logging import get_logger, register_secret, setup_logging
from .core.num import ZERO, D, fmt
from .execution.engine import ExecutionEngine, InstanceLock, OrderRequest, SubmitResult
from .execution.protection import ProtectionManager
from .execution.simulator import SimulatedExchange
from .features import indicators as ind
from .guardian.guardian import Guardian, IntentCheck, State
from .market_data import glissantes as GL
from .market_data.bitvavo_rest import BitvavoError, BitvavoREST
from .market_data.models import Candle, MarketInfo
from .market_data.universe import (
    MarketState,
    check_eligibility,
    data_age_ms,
    diff_markets,
    parse_exchange_ts,
    spread_bps,
)
from .market_data.ws_feed import BLOCKING as WS_BLOCKING
from .market_data.ws_feed import PublicBookFeed
from .notify.notifier import Notifier
from .notify.transactions import collect as collect_trade_notices
from .portfolio import profils as P
from .portfolio.decision import DecisionEngine, HeldPosition, rang_opportunite
from .research.registry import Registry
from .storage.channels import MAX_NEW_PER_CYCLE, CommandInbox, DisplayPublisher, channel_writable
from .storage.db import Database
from .strategies.base import build_strategies

log = get_logger("engine")
INTERVAL = "1h"
ADAPTATIFS_ACTIFS = False  # PATCH 15 : portefeuilles adaptatifs arrêtés (archivés, code conservé)
INTERVAL_MS = 3_600_000
# PATCH 1 (diagnostic de l'inactivité) : le moteur ne gardait en mémoire que les 500 dernières bougies (≈ 20 jours).
# Or chaque stratégie exige au moins 20 signaux passés INDÉPENDANTS (espacés d'un horizon de 24 h) pour estimer son
# espérance : avec 500 bougies c'était presque toujours impossible (« seulement n signaux passés < 20 »), donc AUCUN
# achat. L'historique de décision est porté à 3000 bougies (≈ 125 jours), relu depuis la base du moteur et complété une
# fois par marché auprès de Bitvavo (bougies publiques, fenêtres de 1440).
HISTORY_BARS = 3000
def _resume_bilan(b: dict[str, Any]) -> dict[str, Any]:
    """PATCH 30 : ligne de la liste des bilans (historique), sans les opérations détaillées."""
    f, a = b.get("finances") or {}, b.get("activite") or {}
    return {"jour": b.get("jour"), "statut": b.get("statut"), "performance_eur": f.get("performance_eur"),
            "performance_pct": f.get("performance_pct"), "capital_fin_eur": f.get("capital_fin_eur"),
            "achats": a.get("achats"), "ventes": a.get("ventes"), "operations": len(b.get("operations") or [])}


def invariants_achat(p: Any) -> str | None:
    """PATCH 19 (P0) — invariants d'une proposition d'achat du moteur principal, revérifiés juste avant la soumission.
    Renvoie le motif de l'incohérence, ou None."""
    d = p.details or {}
    from .portfolio import exploration as XP

    if d.get("methode") == XP.METHODE or (d.get("experimental") or {}).get("type") == "exploration":
        # PATCH 29 : exploration contrôlée (simulation, 5 à 10 €, budget 50 €)
        return XP.invariants(d)
    if d.get("methode") == "stratégie expérimentale (PATCH 27)":
        # PATCH 27 : stratégies expérimentales autorisées par le propriétaire (simulation, budget borné)
        from .portfolio import strategies_experimentales as SE

        return SE.invariants(d)
    if d.get("experimental") is not None or d.get("methode") == "mode expérimental (PATCH 25)":
        # PATCH 25 : invariants propres aux positions expérimentales
        from .portfolio import experimental as EX

        motif = EX.invariants(d)
        pe, bp = d.get("perte_estimee_au_stop_eur"), d.get("budget_perte_eur")
        if motif is None and (pe is None or bp is None or float(pe) > float(bp) + 1e-9):
            motif = f"perte au stop {pe} € > budget {bp} €"
        return motif
    if d.get("methode") != "cycle complet (PATCH 15)":
        return None
    t, k, m = d.get("t_statistique"), d.get("seuil_t"), d.get("esperance_nette")
    if m is None or float(m) <= 0:
        return "espérance nette non positive"
    if t is None or k is None or float(t) < float(k):
        return f"t = {t} sous le seuil {k}"
    pe, bp = d.get("perte_estimee_au_stop_eur"), d.get("budget_perte_eur")
    if pe is not None and bp is not None and float(pe) > float(bp) + 1e-9:
        return f"perte au stop {pe} € > budget {bp} €"
    stop, ref = d.get("stop"), d.get("prix_reference_achat")
    if stop is not None and ref is not None and not 0 < float(stop) < float(ref):
        return "stop non situé sous le prix d'entrée"
    return None


def stop_sous_le_marche(p: Any, best_ask: Any, last_price: Any) -> str | None:
    """PATCH 23 (P0) — garde-fou final de TOUT achat : le stop visé doit être sous le prix VIVANT du marché (meilleure
    offre, sinon dernier prix). La série de décision (bougies clôturées) peut être en retard sur un mouvement brutal :
    après une chute dans la bougie en cours, un stop calculé sous la dernière clôture peut se trouver AU-DESSUS du prix
    réel — l'achat serait revendu aussitôt par son propre stop, avec perte. Renvoie le motif du refus, ou None.
    Renforcement seulement : n'autorise ni n'agrandit jamais un achat."""
    stop = (p.details or {}).get("stop")
    vivant = best_ask or last_price
    if stop is None or not vivant:
        return None
    if float(stop) >= float(vivant):
        return (f"stop visé {float(stop):.8g} non situé sous le prix actuel du marché {float(vivant):.8g} "
                "(série de décision en retard sur le prix) : achat refusé")
    return None


# PATCH 19 : version des règles de décision enregistrée dans chaque instantané d'achat (traçabilité)
VERSION_REGLES_DECISION = "patch19-1"
# PATCH 16 (P0) : rafraîchissement horaire borné en REQUÊTES (limite publique Bitvavo : 1000 points de poids par minute,
# une bougie = 1 point) : jusqu'à 60 marchés déjà chargés (1 requête chacun) + 10 premiers chargements (≈ 3 requêtes)
RAFRAICHIR_MAX_CHARGES = 60
RAFRAICHIR_MAX_NOUVEAUX = 10


def erreur_generale(e: BaseException) -> bool:
    """PATCH 18 (P0) : panne GÉNÉRALE de l'accès à Bitvavo (réseau, délai dépassé, erreur serveur, limite de requêtes,
    bannissement temporaire), par opposition à une erreur propre à UN marché (suspendu, retiré, réponse 4xx)."""
    import httpx

    if isinstance(e, (httpx.TransportError, OSError)):
        return True
    return isinstance(e, BitvavoError) and (e.status == 429 or e.status >= 500 or e.code == 105)


def selection_rafraichissement(stale: list[str], deja: set[str]) -> list[str]:
    """Marchés à relire ce cycle, dans l'ordre de priorité reçu (positions détenues d'abord, puis volume)."""
    charges = [m for m in stale if m in deja][:RAFRAICHIR_MAX_CHARGES]
    nouveaux = [m for m in stale if m not in deja][:RAFRAICHIR_MAX_NOUVEAUX]
    garde = set(charges) | set(nouveaux)
    return [m for m in stale if m in garde]
BACKFILL_LIMIT = 1440
# PATCH 23 (refonte) : requêtes de bougies 5 min au plus par cycle de décision (171 marchés suivis -> toutes relues en
# deux cycles au pire ; une requête Bitvavo de bougies pèse 1 sur 1000 par minute)
RAFRAICHIR_COURTES_MAX = 120
# PATCH 23 (complément) : réactivité. Pas de nouvel achat en réévaluation immédiate dans les 10 min qui suivent une
# exécution sur le même marché (pas d'achat-vente-rachat en rafale) ; simples changements de prix réévalués dans la
# limite de 150 ms de calcul par seconde (les positions et les mouvements significatifs passent toujours).
ANTI_ENCHAINEMENT_MS = 10 * 60_000
BUDGET_REACTIF_MS = 150.0
COMMAND_TTL_MS = 10 * 60_000  # une commande non traitée en 10 min expire (sauf pause / arrêt d'urgence)
ALWAYS_VALID_COMMANDS = {"pause", "emergency_stop"}
COALESCED_COMMANDS = {"set_profile", "set_filters"}  # réglages : seule la dernière demande en attente est appliquée
COMMANDS_DURING_LONG_WORK_MS = 2_000  # long chargement de bougies : canal de commandes relu au moins toutes les 2 s
# PATCH 17 : pendant la relecture des bougies (une requête par marché, jusqu'à 70 marchés, plus l'historique long au
# premier démarrage), les carnets étaient figés jusqu'à la fin du cycle de décision : la vigie publiait alors
# « données périmées » (moteur actif) alors que Bitvavo répondait. Ils sont relus au plus toutes les 5 s, comme hors cycle.
PRICES_DURING_LONG_WORK_MS = 5_000
ENTRY_LIMIT_TTL_MS = 15 * 60_000
RECON_OVERLAP_MS = 7 * 86_400_000
COMMAND_FUTURE_TOLERANCE_MS = 60_000  # commande datée du futur (horloge de l'API) : refusée au-delà
ALWAYS_VALID_MAX_AGE_MS = 7 * 86_400_000  # pause / arrêt d'urgence : ignorés au-delà de 7 jours (anti-remplissage)
COMMAND_JOURNAL_RETENTION_MS = 8 * 86_400_000  # journal des commandes prises (moteur) : purge au-delà
COMMAND_SCAN_MS = 86_400_000  # fenêtre de lecture du canal : au-delà du TTL, la commande est journalisée « expirée »
CLOCK_SKEW_ALERT_MS = 5_000  # dérive d'horloge hôte/échange au-delà : alerte et réel refusé (D2)
CLOCK_SYNC_EVERY_MS = 600_000
PURGE_EVERY_MS = 86_400_000
PURGE_BATCH = 50_000  # lignes supprimées au plus par table et par purge (borne la durée du verrou)
OFFICIAL_REST_URL = "https://api.bitvavo.com/v2"
OFFICIAL_WS_PREFIX = "wss://ws.bitvavo.com/"
AUTH_REFRESH_MS = 5_000  # soldes relus chez Bitvavo à chaque cycle de décision (au plus une fois par 5 s)
KNOWN_COMMANDS = {"pause", "emergency_stop", "resume", "activate_real", "deactivate_real", "liquidation_estimate",
                  "liquidation_confirm", "ack_flow", "set_profile", "add_sim_capital", "set_filters",
                  "update_request", "set_radar_mode",
                  # PATCH 21 : mode de la surveillance des baleines (observation, filtre en simulation, arrêt)
                  "set_baleines_mode",
                  # PATCH 25 : mode expérimental de la simulation (désactivé par défaut)
                  "set_experimental",
                  # PATCH 29 : exploration contrôlée de la simulation (désactivée par défaut)
                  "set_exploration",
                  # PATCH 14.2 : clés d'accès (Face ID) et vérification de la phrase de signature
                  "passkey_enroll", "passkey_revoke", "passkey_test", "signature_test"}
MAJ_DEMANDE_TTL_MS = 15 * 60_000
SORTIE_REFUSEE_GARDE_MS = 15 * 60_000  # PATCH 13 : délai avant une nouvelle sortie après un refus post-annulation
# PATCH 10 : fréquence de lecture des bougies des positions détenues (fiche ; affichage seulement)
GRAPH_REFRESH_MS = (("1m", 60_000), ("5m", 300_000), ("15m", 300_000), ("1h", 300_000), ("4h", 900_000),
                    ("1d", 900_000))  # PATCH 8 : une demande de mise à jour non prise par l'agent de l'hôte expire
# ajout de capital FICTIF (simulation seulement) : bornes par apport et sur le cumul des apports fictifs
SIM_DEPOSIT_MIN_EUR = D("1")
SIM_DEPOSIT_MAX_EUR = D("100000")
SIM_DEPOSITS_TOTAL_MAX_EUR = D("1000000")



RESIDU_NEGLIGEABLE_EUR = D("0.01")


def etat_petite_position(st: MarketState | None, qty: Decimal, ps: Any) -> dict[str, Any]:
    """PATCH 13 — état précis d'une position NON protégée (affichage et notification ; ne décide rien) :
    - DECLENCHEE : le stop s'est déclenché chez l'échange, vente en cours ;
    - RESIDU_NEGLIGEABLE : valeur <= 0,01 € (invendable, aucune protection possible ni utile ; pas d'alerte) ;
    - VENTE_IMPOSSIBLE_MINIMUM : valeur sous le minimum de vente du marché : aucune vente ni stop n'est accepté par
      Bitvavo (erreurs 212/217) ; aucun rachat automatique pour atteindre le minimum ; position résiduelle NON protégée.
    Sinon : aucun changement (l'état d'origine et sa raison restent affichés)."""
    if getattr(ps, "state", "") == "TRIGGERED":
        return {"etat": "DECLENCHEE", "raison": "protection déclenchée chez l'échange : vente en cours (prix non garanti)"}
    if st is None or not st.best_bid:
        return {}
    val = qty * st.best_bid
    m = st.info
    if val <= RESIDU_NEGLIGEABLE_EUR:
        return {"etat": "RESIDU_NEGLIGEABLE", "alerte": False,
                "raison": f"reste négligeable ({val:.4f} € ≤ 0,01 €) : invendable chez Bitvavo, aucune protection possible ni "
                          "nécessaire ; conservé dans la comptabilité"}
    if val < m.min_order_quote or qty < m.min_order_base:
        return {"etat": "VENTE_IMPOSSIBLE_MINIMUM",
                "raison": f"position résiduelle NON protégée : {val:.2f} € < minimum de vente du marché "
                          f"({m.min_order_quote} €) — Bitvavo refuse vente et stop sous ce minimum ; aucun rachat "
                          "automatique ; vente ou nouvelle protection dès que la valeur repasse au-dessus du minimum"}
    return {}


def display_fields(st: MarketState, df: Any) -> dict[str, Any]:
    """Champs d'AFFICHAGE de l'onglet Marchés (refonte graphique) : prix, variation 24 h (ticker Bitvavo) et
    mini-graphique (clôtures 1 h des 48 dernières heures, si les bougies sont déjà chargées). Lecture seule de
    données existantes : n'intervient dans aucune décision, aucun calcul de risque ni d'ordre. Absent = None."""
    out: dict[str, Any] = {"base": st.info.base, "price": None, "variation_24h": None, "sparkline": None}
    try:
        if st.last_price:
            out["price"] = float(st.last_price)
            if st.open_24h and st.open_24h > 0:
                out["variation_24h"] = round(float(st.last_price / st.open_24h - 1), 6)
        if df is not None and len(df) >= 2:
            closes = [float(x) for x in df["close"].iloc[-48:]]
            out["sparkline"] = [float(f"{x:.6g}") for x in closes]
    except Exception:  # noqa: BLE001 — un champ d'affichage ne doit jamais faire échouer le cycle
        log.warning("champs d'affichage indisponibles", extra={"data": {"market": st.info.market}})
    return out

class Engine:
    def __init__(self, settings: Settings, db: Database, rest: Any, clock: Clock | None = None,
                 limits: HardLimits | None = None, state_key: bytes | None = None,
                 command_key: bytes | None = None, store_path: Path | None = None,
                 commands_path: Path | None = None, display_path: Path | None = None, *,
                 precontrole_papier: bool = False) -> None:
        self.s, self.db, self.rest = settings, db, rest
        self.precontrole_papier = precontrole_papier  # activable explicitement par le labo, pas par l'API
        self.clock = clock or Clock()
        # canal d'ENTRÉE (lecture seule, contenu non fiable) et canal de SORTIE (écriture seule, jamais relu) :
        # aucun des deux n'est la base du moteur
        self.inbox = CommandInbox(commands_path or settings.commands_file)
        self.display = DisplayPublisher(db, display_path or settings.display_file, self.clock.now_ms)
        self._auth: AuthCapital | None = None
        self._auth_cache: tuple[int, list[dict[str, Any]]] | None = None
        self.limits = limits or HardLimits.load()
        self.params = load_strategy_params()
        from .core.engine_store import EngineStore

        self.store = EngineStore(store_path, state_key) if (store_path is not None and state_key) else None
        self.guardian = Guardian(db, self.limits, settings.real_trading_server_flag, settings.role, self.clock.now_ms,
                                 state_key=state_key, store=self.store)
        self._realloc: dict[str, dict[str, Any]] = {"simulation": {}, "real": {}}  # en mémoire du moteur seulement
        self._liq_estimate: dict[str, Any] | None = None
        self.registry = Registry(db, self.clock.now_ms, settings.role)
        self.notifier = Notifier(db, self.clock.now_ms)
        self.markets: dict[str, MarketInfo] = {}
        self.states: dict[str, MarketState] = {}
        self.candles: dict[str, pd.DataFrame] = {}
        # PATCH 23 (refonte) : bougies courtes CLÔTURÉES par marché (mémoire seule) -> séries horaires glissantes
        self.cadence = settings.cadence_decision if settings.cadence_decision in ("glissante", "horaire") else "glissante"
        self.courts: dict[str, GL.TamponCourt] = {}
        self._series: dict[str, tuple[tuple[int, int, int], pd.DataFrame | None, dict[str, Any]]] = {}
        # PATCH 23 (complément) : réactivité en temps réel (détection incrémentale + réévaluation immédiate)
        from .analyse.manquees import JournalManquees
        from .analyse.reactif import Reacteur
        self.reactivite = settings.reactivite if settings.reactivite in ("evenementielle", "arret") else "evenementielle"
        self.reacteur = Reacteur()
        self._file_reactive: dict[str, dict[str, Any]] = {}
        self._px_evalue: dict[str, float] = {}
        self._verrou_decision = asyncio.Lock()   # cycle normal et réévaluations immédiates : jamais en même temps
        self._formation = False                  # vrai pendant une réévaluation immédiate (bougie en formation)
        self.lat_interne_ms: deque[float] = deque(maxlen=2000)    # réception -> début de l'évaluation
        self.lat_evaluation_ms: deque[float] = deque(maxlen=2000)  # durée de l'évaluation
        self.lat_reseau_ms: deque[float] = deque(maxlen=2000)      # horodatage échange -> réception (réseau + échange)
        self.lat_ordre_ms: deque[float] = deque(maxlen=500)        # soumission -> réponse de l'exécuteur
        self.evaluations_reactives = 0
        self._etapes: dict[str, Any] = {}                          # PATCH 25 : étapes de la réévaluation en cours
        self.lat_etapes_ms: dict[str, deque[float]] = {}
        self._journal_reactif: deque[dict[str, Any]] = deque(maxlen=100)
        self.manquees = JournalManquees()          # PATCH 23 : opportunités manquées (observation seule)
        from .analyse.journal_decisions import JournalDecisions
        self.journal_decisions = JournalDecisions()   # PATCH 29 : apprentissage 1/5/15/30/60 min (observation seule)
        self._journal_decisions_pub = 0
        from .portfolio.experimental import Mutualisation
        self._debuts_decide: deque[int] = deque(maxlen=61)   # PATCH 28 : débuts des 60 derniers intervalles
        from .analyse.contrefactuel import Fournisseur
        self.fournisseur_cf = Fournisseur(self._barres_5m, lambda m: self.candles.get(m))   # PATCH 28
        self.mutualisation = Mutualisation()       # PATCH 25 : mode expérimental (calculée seulement s'il est actif)
        from .portfolio.strategies_experimentales import Flux15m
        self.flux_exp = Flux15m()                  # PATCH 27 : bougies 15 min des stratégies expérimentales
        try:                                       # repris après un redémarrage ou une mise à jour (rien n'est perdu)
            self.manquees.restaurer(self.db.kv_get("opportunites_manquees_etat"))
        except Exception:  # noqa: BLE001 — un journal illisible n'empêche jamais le démarrage
            log.warning("journal des opportunités manquées non relu (repart vide)", exc_info=True)
        try:                                       # PATCH 29 : journal d'apprentissage des décisions, repris
            from .analyse import journal_decisions as JD
            self.journal_decisions.restaurer(self.db.kv_get(f"{JD.CLE}_etat"))
        except Exception:  # noqa: BLE001
            log.warning("journal d'apprentissage des décisions non relu (repart vide)", exc_info=True)
        if self.db is not None and not getattr(self.db, "read_only", False):
            try:                                   # PATCH 25 : profils manuels -> gestion automatique (une seule fois)
                self.migrer_profil()
            except Exception:  # noqa: BLE001 — la migration n'empêche jamais le démarrage (rien n'est modifié)
                log.warning("migration vers la gestion automatique du risque non enregistrée", exc_info=True)
        self.requetes_courtes = 0
        self.erreurs_courtes = 0
        sim = self.params["simulation"]
        self.fee_taker, self.fee_maker = D(sim["fee_taker"]), D(sim["fee_maker"])
        self.strategies = build_strategies(self.params)
        self.decider = DecisionEngine(self.strategies, self.limits, self.fee_taker, self.fee_maker,
                                      self.params.get("risk_weights"))
        self.paper: SimulatedExchange | None = None
        self.paper_exec: ExecutionEngine | None = None
        self.real_exec: ExecutionEngine | None = None
        self.real_exchange: Any = None
        self.protect: dict[str, ProtectionManager] = {}
        self.last_markets_ms = 0
        self.last_decision_ms = 0
        self.last_recon_ms = 0
        self.last_ticker_ms = 0
        self.last_data_ms = 0  # dernière RÉCEPTION réussie et changeante des carnets (jamais l'heure de fin de cycle)
        self._carnets_lus_ms = 0  # PATCH 17 : dernière lecture réussie des carnets (même figés)
        self._echec_carnets = False  # PATCH 17 : dernière lecture des carnets en échec -> données non fraîches
        self.derniere_erreur: dict[str, Any] | None = None  # PATCH 17 : erreur de boucle, distincte de la fraîcheur
        self.erreurs_bougies = 0  # PATCH 17 : relectures de bougies en échec (marché ignoré ce cycle, jamais décidé)
        # PATCH 18 (P0) : erreurs ISOLÉES du dernier cycle de décision (une position, l'analyse d'un marché). Elles ne
        # bloquent plus la décision des autres marchés ; elles sont publiées (battement de cœur, diagnostic), jamais tues.
        self.erreurs_isolees: dict[str, Any] = {"positions": {}, "analyse": {}, "ms": 0}
        self.cycles_decision = 0  # PATCH 18 (P0) : cycles de décision RÉELLEMENT exécutés (preuve que decide tourne)
        self.dernier_decide_ms = 0
        self.duree_decide_ms = 0  # PATCH 18 (P0) : durée du dernier cycle de décision (analyse + classement + soumissions)
        self.last_snapshot_ms = 0
        self.last_fee_refresh_ms = 0
        self.clock_skew_ms = 0  # heure de l'échange − heure locale (D2) ; 0 tant que non mesuré
        self.clock_skew_known = False
        self.last_clock_sync_ms = -CLOCK_SYNC_EVERY_MS
        self.last_purge_ms = 0
        self._last_px: dict[str, Decimal] = {}  # dernier prix connu par actif (D5)
        self._open_orders_checked = False
        self.command_key = command_key  # vérifie les commandes sensibles signées par le propriétaire
        self._stops_figes: dict[tuple[str, str], tuple[Decimal, Decimal]] = {}  # PATCH 16 : stops reconstitués figés
        self._sorties_refusees: dict[tuple[str, str], int] = {}  # PATCH 13 : (mode, marché) -> instant du refus
        self._derniere_intention_sortie: dict[tuple[str, str], str] = {}  # PATCH 16 : (mode, marché) -> intent_id
        from .analyse.haute_frequence import AnalyseurHF
        self.hf = AnalyseurHF()  # PATCH 14 : analyse haute fréquence (chaque seconde)
        from .baleines.surveillance import SurveillanceBaleines
        # PATCH 21 : surveillance des baleines (données publiques ; observation par défaut ; jamais d'effet en réel)
        self.baleines = SurveillanceBaleines(str((self.db.kv_get("baleines_mode") or {}).get("mode") or "observation"))
        try:
            self.baleines.restaurer(self.db.kv_get("baleines"))
        except Exception:  # noqa: BLE001 — journal d'affichage illisible : repris vide, rien n'est supprimé en base
            log.warning("journal des baleines non relu au démarrage")
        self.hf_recus = 0
        self._hf_hist: set[str] = set()
        self.evenementiel: Any = None  # PATCH 14 : stratégie événementielle (désactivable, jamais en réel)
        self.anticipation: Any = None  # correction du PATCH 14 : 3 méthodes d'entrée anticipée, OBSERVATION seulement
        self.sorties_dynamiques: Any = None  # correction du PATCH 14 : sorties dynamiques, OBSERVATION seulement
        self.adaptatif: Any = None  # PATCH 14 final : trading adaptatif à court terme, OBSERVATION (portefeuilles virtuels)
        self._init_evenementiel()
        # phase 7 : surveillance du disque (backend/core/disk.py) ; en « critique », écritures non critiques suspendues
        self.disk_th = DiskThresholds.from_env()
        self.disk_level = OK
        self.disk_free_mb: float | None = None
        self.disk_full_errors = 0
        self._last_hb_ms = 0
        # contre-expertise phase 7 (D2) : après un refus d'écriture (ENOSPC / SQLITE_FULL) le niveau reste
        # « critique » au moins ce délai, même si statvfs voit de la place (inodes, quota, tmpfs) : pas d'oscillation
        self._enospc_until_ms = 0
        self.enospc_hold_ms = 10 * 60_000
        # (D3) fin du dernier cycle de boucle : la vigie ne doit pas masquer une boucle figée
        self.last_cycle_ms = 0
        self.frozen_after_ms = 10 * 60_000
        # clôture phase 7 (remarque 8) : boucle figée au-delà de ce délai => sortie du processus pour que Docker le
        # relance (restart: unless-stopped). Redémarrage sûr : verrou d'instance, journal idempotent, réconciliation
        # si le réel était actif (vérifié par kill -9 dans deploy_check.sh et incident_check.sh). None = jamais.
        self.frozen_exit_after_ms = 15 * 60_000
        self.on_frozen: Any = None
        self._frozen_exit_done = False
        self._display_crit_ms = 0
        # clôture phase 7 (remarque 9) : /ticker/book ne porte AUCUN horodatage de l'échange (mesuré : 426/426
        # marchés). Défense contre un flux « reçu à l'instant mais figé » (cache, réponse rejouée) : si l'ensemble des
        # carnets est strictement identique au-delà de ce délai, les données prennent l'âge de leur dernier changement.
        self.frozen_feed_ms = 120_000
        self._book_fp: str | None = None
        self._book_fp_since_ms = 0
        self._book_fp_n = 0  # lectures RÉUSSIES consécutives identiques (un trou sans lecture n'est pas un flux figé)
        self.frozen_feed_reads = 3
        self.feed_frozen = False
        # phase 8 : carnet WebSocket PUBLIC horodaté par l'échange (backend/market_data/ws_feed.py), garde-fou de
        # fraîcheur et de cohérence ; None = désactivé (tests, faux Bitvavo, NELYQOR_WS_FEED=0)
        self.ws_feed: PublicBookFeed | None = None
        self.ws_alert_after_ms = 60_000
        self._ws_down_since_ms = 0
        self._last_ws_markets_ms = 0
        self._last_bilan_ms = 0  # phase 8 : bilan financier + apprentissage en ombre, une fois par heure
        self._backfilled: set[str] = set()  # marchés dont l'historique long a été complété dans ce processus
        # mise à jour « Stratégies » : explication des décisions et piliers d'analyse (affichage seulement)
        self._exits: dict[str, list[dict[str, Any]]] = {"simulation": [], "real": []}
        self._piliers_cache: dict[str, tuple[int, dict[str, Any]]] = {}
        self._trades_by_market: dict[str, list[dict[str, Any]]] = {}

    @property
    def writes_suspended(self) -> bool:
        """Disque presque plein : décisions, nouvelles entrées, instantanés, bougies hors positions et purge
        suspendus ; suivi des ordres, ventes, protections et battement de cœur continuent."""
        return self.disk_level == CRITIQUE

    def _disk_paths(self) -> list[Path]:
        out = [] if self.db.path == ":memory:" else [Path(self.db.path).parent]
        if self.store is not None:
            out.append(self.store.path.parent)
        return [p for p in out if p.exists()]

    def check_disk(self) -> str:
        """Mesure l'espace libre (base du moteur, magasin d'état) et applique les seuils ; notifie chaque passage
        en alerte / critique et la reprise. Ne lève jamais : une mesure impossible laisse le niveau inchangé."""
        paths = self._disk_paths()
        if not paths:
            return self.disk_level
        try:
            free = min(free_mb(p)[0] for p in paths)
            inodes_low = any(inodes_exhausted(p) for p in paths)
        except OSError as e:
            log.warning("mesure de l'espace disque impossible", extra={"data": {"err": repr(e)}})
            return self.disk_level
        self.disk_free_mb = free
        new = CRITIQUE if inodes_low else next_level(self.disk_level, free, self.disk_th)
        if new != CRITIQUE and self.clock.now_ms() < self._enospc_until_ms:
            new = CRITIQUE  # refus d'écriture récent : statvfs ne dit pas tout (inodes, quota) — D2
        self._set_disk_level(new)
        return self.disk_level

    def _set_disk_level(self, new: str) -> None:
        old, self.disk_level = self.disk_level, new
        if new == old:
            return
        free = f"{self.disk_free_mb:.0f} Mo libres" if self.disk_free_mb is not None else "espace inconnu"
        if new == CRITIQUE:
            log.error("DISQUE PRESQUE PLEIN : écritures non critiques suspendues", extra={"data": {"libre_mo": self.disk_free_mb}})
            self.notifier.notify("disque", f"Disque presque plein ({free}) : décisions et nouvelles entrées SUSPENDUES, "
                                 "protections et ventes maintenues. Libérer de l'espace (docs/RUNBOOKS.md).",
                                 dedup_key="disque-critique")  # clé STABLE : jamais de rafale (D2)
        elif new == OK and old == CRITIQUE or new != OK and old == OK:
            msg = (f"Espace disque revenu ({free}) : écritures reprises." if new == OK
                   else f"Espace disque faible ({free}) : libérer de l'espace avant saturation.")
            log.warning(msg)
            self.notifier.notify("disque", msg, dedup_key=f"disque-{new}")
        else:
            log.warning("niveau disque", extra={"data": {"de": old, "vers": new, "libre_mo": self.disk_free_mb}})

    def on_disk_full(self, e: BaseException) -> None:
        """Écriture refusée faute de place (SQLITE_FULL / ENOSPC) : la transaction est annulée par SQLite (base
        intacte) ; passage immédiat en « critique »."""
        self.disk_full_errors += 1
        # D2 : maintien en « critique » SEULEMENT si statvfs contredit le refus (place apparente, mais inodes ou quota
        # épuisés) ; un disque réellement plein reprend dès que la place revient (hystérésis normale).
        # Clôture phase 7 : le maintien inconditionnel retardait de 10 min la reprise après un vrai disque plein
        # (incident_check.sh, run 46122339771 : 3 échecs « disque libéré »).
        try:
            paths = self._disk_paths()
            apparent = min(free_mb(p)[0] for p in paths) if paths else 0.0
        except OSError:
            apparent = 0.0
        if apparent >= self.disk_th.crit_free_mb:
            self._enospc_until_ms = self.clock.now_ms() + self.enospc_hold_ms
        if self.disk_level != CRITIQUE:
            self._set_disk_level(CRITIQUE)
        log.error("écriture refusée : disque plein", extra={"data": {"err": repr(e)[:200], "n": self.disk_full_errors}})

    def _check_emergency_file(self) -> None:
        if self.store is None:
            return
        flag = self.store.path.parent / "ARRET_URGENCE"
        if flag.exists():
            try:
                stamp = flag.stat().st_mtime_ns
            except OSError:
                stamp = 0
            self.guardian.emergency_stop("ssh")
            try:
                flag.rename(flag.with_name(f"ARRET_URGENCE.applique-{self.clock.now_ms()}"))
            except OSError:
                pass  # le blocage en mémoire reste actif
            # une clé par DÉPÔT du drapeau (date du fichier) : si le renommage échoue, pas d'alerte toutes les 5 s
            self.notifier.notify("incident", "Arrêt d'urgence appliqué (canal SSH du moteur)",
                                 dedup_key=f"arret-urgence-ssh-{stamp}")

    # ------------------------------------------------------------ état réel protégé
    def _kv_get(self, key: str, default: Any, mode: str) -> Any:
        """Données qui pilotent des ordres RÉELS (stops, périmètre exclu) : magasin du moteur si disponible."""
        if mode == "real" and self.store is not None:
            return self.store.get(key, default)
        return self.db.kv_get(key, default)

    def _kv_set(self, key: str, value: Any, mode: str) -> None:
        if mode == "real" and self.store is not None:
            self.store.set(key, value)
        self.db.kv_set(key, value, self.clock.now_ms())  # copie d'affichage (PWA)

    # ------------------------------------------------------------ compat : exécuteur « principal »
    @property
    def exec(self) -> ExecutionEngine | None:
        """Exécuteur des NOUVELLES entrées : réel si REEL_AUTORISE, sinon simulation."""
        if self.guardian.state == State.REAL and self.real_exec is not None:
            return self.real_exec
        return self.paper_exec

    def execs(self) -> list[ExecutionEngine]:
        return [e for e in (self.paper_exec, self.real_exec) if e is not None]

    # ------------------------------------------------------------ démarrage
    def start(self) -> None:
        now = self.clock.now_ms()
        self.last_cycle_ms = now  # D3 : une boucle qui ne termine jamais son PREMIER cycle est aussi détectée
        self.db.kv_set("hard_limits_sha256", self.limits.sha256, now)
        self.db.kv_set("strategy_params_version", self.params.get("version"), now)
        self.guardian.init_state()
        self.guardian.verify_integrity()
        # Redémarrage alors que le réel était actif : passer par la réconciliation avant toute entrée.
        if self.guardian.state == State.REAL:
            self.guardian.enter_reconciliation("redémarrage : réconciliation obligatoire")
        # Commandes interrompues par un crash : jamais rejouées automatiquement.
        self.db.exec("UPDATE control_commands SET status='done', processed_ms=?, result=? WHERE status='processing'",
                     (now, json.dumps({"ok": False, "reasons": ["interrompue par un redémarrage : non rejouée"]}, ensure_ascii=False)))
        for s in self.strategies:
            self.registry.register(s.name, self.params["version"], self.params[s.name])

    def attach_real_exchange(self, ex: Any) -> None:
        self.real_exchange = ex
        if self.markets:
            self._init_real_exec()

    def _init_real_exec(self) -> None:
        if self.real_exchange is None or self.real_exec is not None:
            return
        self.real_exec = ExecutionEngine(self.db, self.real_exchange, self.guardian, self.markets, "real",
                                         self.s.bitvavo_operator_id, self.clock.now_ms, taker_fee=self.fee_taker)
        self.protect["real"] = ProtectionManager(self.real_exec)

    # ------------------------------------------------------------ données
    async def refresh_markets(self) -> None:
        raw = await self.rest.markets()
        new = {m.market: m for m in (MarketInfo.from_bitvavo(d) for d in raw)}
        changes = diff_markets(self.markets, new) if self.markets else {"listed": list(new), "delisted": [],
                                                                         "status_changed": []}
        now = self.clock.now_ms()
        with self.db.tx() as c:
            for m in new.values():
                c.execute("INSERT INTO markets(market,base,quote,status,meta,first_seen_ms,last_seen_ms) VALUES(?,?,?,?,?,?,?)"
                          " ON CONFLICT(market) DO UPDATE SET status=excluded.status, meta=excluded.meta,"
                          " last_seen_ms=excluded.last_seen_ms, delisted_ms=NULL",
                          (m.market, m.base, m.quote, m.status, json.dumps(m.raw), now, now))
            for d in changes["delisted"]:
                c.execute("UPDATE markets SET delisted_ms=? WHERE market=?", (now, d))
        # mise à jour EN PLACE : les exécuteurs partagent ce dictionnaire
        self.markets.clear()
        self.markets.update(new)
        for k, m in new.items():
            if k in self.states:
                self.states[k].info = m
            else:
                self.states[k] = MarketState(m)
        if self.paper is None:
            self._init_paper()
        else:
            self.paper.markets = dict(new)
        self._init_real_exec()
        self.last_markets_ms = now

    def _init_paper(self) -> None:
        self.paper = SimulatedExchange(list(self.markets.values()), {"EUR": self.capital_initial()},
                                       self.fee_maker, self.fee_taker, self.clock.now_ms)
        self.paper_exec = ExecutionEngine(self.db, self.paper, self.guardian, self.markets, "simulation",
                                          self.s.bitvavo_operator_id, self.clock.now_ms, taker_fee=self.fee_taker)
        self.protect["simulation"] = ProtectionManager(self.paper_exec)
        self._replay_paper_state()

    def _replay_paper_state(self) -> None:
        """Après redémarrage : reconstitue les soldes papier depuis le journal. Les ordres papier ouverts ne
        survivent pas à un redémarrage du simulateur : ils sont marqués annulés (les stops seront reposés)."""
        assert self.paper is not None
        led = self._ledger("simulation")
        self.paper.available = {"EUR": led.s.cash.get("EUR", ZERO)}
        for sym, p in led.s.positions.items():
            if p.qty > 0:
                self.paper.available[sym] = p.qty
        self.db.exec("UPDATE intents SET status='canceled', reserved_quote='0', reserved_base='0', "
                     "last_error='simulateur redémarré' WHERE mode='simulation' AND status IN "
                     "('new','partiallyFilled','awaitingTrigger','PENDING','SUBMITTING','UNKNOWN')")

    def _book_freshness(self, books: list[dict[str, Any]], now: int) -> int:
        """Heure de réception à retenir pour ces carnets : `now`, sauf si TOUS les carnets sont identiques sur au moins
        `frozen_feed_reads` lectures réussies consécutives étalées sur plus de `frozen_feed_ms` (flux figé) : alors
        l'heure du dernier changement, ce qui les rend périmés."""
        import hashlib

        h = hashlib.sha256()
        for b in sorted(books, key=lambda x: str(x.get("market"))):
            h.update("|".join(str(b.get(k)) for k in ("market", "bid", "ask", "bidSize", "askSize")).encode())
            h.update(b"\n")
        fp = h.hexdigest()
        if not books or fp != self._book_fp:
            self._book_fp, self._book_fp_since_ms, self._book_fp_n = fp, now, 1
            if self.feed_frozen:
                log.warning("flux des carnets de nouveau changeant : données reprises")
            self.feed_frozen = False
            return now
        self._book_fp_n += 1
        if self._book_fp_n < self.frozen_feed_reads or now - self._book_fp_since_ms <= self.frozen_feed_ms:
            return now
        if not self.feed_frozen:
            self.feed_frozen = True
            log.error("flux des carnets FIGÉ : données traitées comme périmées",
                      extra={"data": {"depuis_ms": self._book_fp_since_ms}})
            self.notifier.notify("incident", "Flux de prix Bitvavo figé (carnets identiques depuis plus de 2 min) : "
                                 "aucune nouvelle entrée tant qu'il ne change pas.",
                                 dedup_key=f"flux-fige-{self._book_fp_since_ms}")
        return self._book_fp_since_ms

    async def refresh_tickers(self) -> None:
        now = self.clock.now_ms()
        books = await self.rest.ticker_book()
        vols = {t["market"]: t for t in await self.rest.ticker_24h()} if now - self.last_ticker_ms > 60_000 else {}
        received = self._book_freshness(books, now)
        for b in books:
            st = self.states.get(b["market"])
            if st is None:
                continue
            st.best_bid = D(b["bid"]) if b.get("bid") else None
            st.best_ask = D(b["ask"]) if b.get("ask") else None
            st.ts_received_ms = received
            st.ts_market_ms = parse_exchange_ts(b.get("timestamp"))  # nul/non entier : inconnu (D9)
            if st.best_bid and st.best_ask and self.paper:
                self.paper.set_book(b["market"], [(st.best_bid, b.get("bidSize") or "0")],
                                    [(st.best_ask, b.get("askSize") or "0")])
                if self.paper.on_book(b["market"]):  # PATCH 1 : ordres limités au repos traversés par le carnet
                    self._remplis_hors_cycle = True  # PATCH 6 : protection vérifiée dès ce cycle (achat ou partiel)
                if self.paper.check_triggers(b["market"]):  # stops papier évalués sur le meilleur bid réel
                    self._remplis_hors_cycle = True  # PATCH 13 : stop déclenché -> protection et état revus AUSSITÔT
        for m, t in vols.items():
            st = self.states.get(m)
            if st:
                st.last_price = D(t["last"]) if t.get("last") else st.last_price
                st.quote_volume_24h = D(t.get("volumeQuote") or 0)
                st.open_24h = D(t["open"]) if t.get("open") else st.open_24h  # affichage seulement
        if vols:
            self.last_ticker_ms = now
        self._echec_carnets = False
        self._carnets_lus_ms = now
        if not self.feed_frozen:  # flux figé : la dernière donnée FRAÎCHE reste celle d'avant le gel (clôture phase 7)
            self.last_data_ms = now

    def donnees_fraiches(self, now: int | None = None) -> bool:
        """PATCH 17 — fraîcheur RÉELLE des prix : dernière lecture des carnets réussie, flux non figé, âge ≤
        `max_stale_ms`. Indépendante de la santé de la boucle (une erreur de décision n'est pas une donnée périmée)."""
        now = self.clock.now_ms() if now is None else now
        return (not self.feed_frozen and not self._echec_carnets
                and now - self.last_data_ms <= self.limits.max_stale_ms)

    async def _prix_pendant_long_travail(self) -> None:
        """PATCH 17 : relecture des carnets au plus toutes les 5 s pendant un long travail réseau (bougies). Mêmes
        effets qu'un cycle rapide (stops papier évalués sur le meilleur bid, horodatage de réception). Ne lève pas :
        un échec rend seulement les données non fraîches, comme hors cycle."""
        if self.clock.now_ms() - self._carnets_lus_ms < PRICES_DURING_LONG_WORK_MS and not self._echec_carnets:
            return
        try:
            await self.refresh_tickers()
        except Exception as e:  # noqa: BLE001
            self._echec_carnets = True
            log.warning("carnets non relus pendant la relecture des bougies", extra={"data": {"err": type(e).__name__}})

    def _store_candles(self, m: str, rows: list[Any], now: int) -> int:
        cs = [Candle.from_bitvavo(r) for r in rows]
        cs = [c for c in cs if c.ts + INTERVAL_MS <= now]  # bougie en cours exclue : pas de fuite
        if cs:
            # PATCH 16 — horodatage de RÉCEPTION par bougie (contrat « reçue ≤ décision ») : la première réception est
            # conservée ; une bougie déjà connue et identique ne change pas ; une bougie RÉVISÉE (valeurs différentes)
            # prend l'heure de réception de la révision (c'est la seule information connue à cet instant) et est
            # comptée, jamais remplacée en silence.
            rows_new = [(m, INTERVAL, k.ts, fmt(k.open), fmt(k.high), fmt(k.low), fmt(k.close), fmt(k.volume),
                         now, "bitvavo") for k in cs]
            ts_min, ts_max = min(k.ts for k in cs), max(k.ts for k in cs)
            with self.db.tx() as c:
                old = {int(r["ts"]): (r["open"], r["high"], r["low"], r["close"], r["volume"]) for r in c.execute(
                    "SELECT ts, open, high, low, close, volume FROM candles WHERE market=? AND interval=? AND ts>=? "
                    "AND ts<=?", (m, INTERVAL, ts_min, ts_max)).fetchall()}
                a_ecrire = [r for r in rows_new if old.get(r[2]) != r[3:8]]
                revisions = sum(1 for r in a_ecrire if r[2] in old)
                c.executemany(
                    "INSERT INTO candles VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(market, interval, ts) DO UPDATE SET "
                    "open=excluded.open, high=excluded.high, low=excluded.low, close=excluded.close, "
                    "volume=excluded.volume, received_ms=excluded.received_ms, source=excluded.source", a_ecrire)
            if revisions:
                tot = int(self.db.kv_get("bougies_revisees", 0) or 0) + revisions
                self.db.kv_set("bougies_revisees", tot, now)
                log.warning("bougies révisées par la source", extra={"data": {"market": m, "n": revisions}})
        return len(cs)

    async def _backfill(self, m: str, now: int) -> None:
        """Complète une fois l'historique long (HISTORY_BARS) si la base en couvre moins de 98 % (premier démarrage,
        trous après une coupure). Échec non bloquant : le moteur décide avec ce qu'il a (et refuse faute d'historique)."""
        start = (now // INTERVAL_MS - HISTORY_BARS) * INTERVAL_MS
        r = self.db.one("SELECT COUNT(*) n FROM candles WHERE market=? AND interval=? AND ts>=?", (m, INTERVAL, start))
        self._backfilled.add(m)
        if r and int(r["n"]) >= 0.98 * HISTORY_BARS:
            return
        cursor = start
        try:
            while cursor + INTERVAL_MS <= now:
                end = min(cursor + BACKFILL_LIMIT * INTERVAL_MS, now // INTERVAL_MS * INTERVAL_MS)
                rows = await self.rest.candles(m, INTERVAL, limit=BACKFILL_LIMIT, start=cursor, end=end)
                self._store_candles(m, rows, now)
                if end <= cursor:
                    break
                cursor = end
        except Exception as e:  # noqa: BLE001
            log.warning("historique long incomplet", extra={"data": {"market": m, "err": type(e).__name__}})

    async def refresh_candles(self, markets: list[str], limit: int = 500) -> None:
        now = self.clock.now_ms()
        echecs: list[str] = []
        derniere: Exception | None = None
        for m in markets:
            # PATCH 6 : un premier chargement (historique de 3000 bougies × 20 marchés) peut durer plusieurs minutes ;
            # les commandes (arrêt d'urgence en tête, changement de profil) ne doivent pas attendre la fin du cycle
            if self.clock.now_ms() - getattr(self, "_cmd_last_ms", 0) >= COMMANDS_DURING_LONG_WORK_MS:
                await self._safe_commands()
            await self._prix_pendant_long_travail()  # PATCH 17
            try:
                rows = await self.rest.candles(m, INTERVAL, limit=limit)
            except Exception as e:  # noqa: BLE001
                # PATCH 17 : un seul marché en échec (suspendu, retiré, 404, 429 après tentatives) faisait échouer TOUT
                # le cycle de décision, réessayé toutes les 5 s, puis la mise en pause après 5 échecs, avec un faux
                # « données périmées ». Ce marché garde ses bougies en retard : `decide` le refuse (« bougies horaires
                # en retard »), aucune décision n'est prise sur lui. Si TOUS échouent, l'erreur remonte comme avant.
                echecs.append(m)
                derniere = e
                continue
            n = self._store_candles(m, rows, now)
            if m not in self._backfilled and not self.writes_suspended:
                await self._backfill(m, now)
            if n or m in self._backfilled:
                db_rows = self.db.q("SELECT ts, open, high, low, close, volume FROM candles WHERE market=? AND "
                                    "interval=? AND ts + ? <= ? AND received_ms <= ? ORDER BY ts DESC LIMIT ?",
                                    (m, INTERVAL, INTERVAL_MS, now, now, HISTORY_BARS))
                if db_rows:
                    df = pd.DataFrame([{"ts": int(r["ts"]), "open": float(r["open"]), "high": float(r["high"]),
                                        "low": float(r["low"]), "close": float(r["close"]),
                                        "volume": float(r["volume"])} for r in db_rows]).set_index("ts").sort_index()
                    self.candles[m] = df[~df.index.duplicated(keep="last")]
        if echecs:
            self.erreurs_bougies += len(echecs)
            log.warning("bougies non relues : marchés ignorés ce cycle (aucune décision sur eux)",
                        extra={"data": {"n": len(echecs), "marches": echecs[:10], "err": type(derniere).__name__}})
            # PATCH 18 (P0) : avant, si TOUS les marchés demandés échouaient, le cycle entier échouait. Entre deux heures,
            # la liste ne contient souvent qu'UN marché (le seul encore en retard, par ex. une position sur un marché
            # suspendu) : son échec annulait CHAQUE cycle de décision (aucun achat, nulle part) pendant que les stops
            # continuaient de vendre. Ces marchés gardent leurs bougies en retard : `decide` les refuse (« bougies
            # horaires en retard ») ; les autres sont décidés normalement. Seule une panne GÉNÉRALE (Bitvavo injoignable,
            # erreur serveur, limite de requêtes) sur TOUS les marchés demandés fait encore échouer le cycle, comme avant.
            if derniere is not None and len(echecs) == len(markets) and erreur_generale(derniere):
                raise derniere

    async def refresh_courtes(self, markets: list[str], maximum: int = RAFRAICHIR_COURTES_MAX) -> None:
        """PATCH 23 (refonte) — bougies 5 min CLÔTURÉES des marchés suivis : 1 requête complète au premier chargement
        (1440 bougies, 120 h), puis seulement les bougies manquantes (+ 2 pour une éventuelle révision par la source).
        Au plus `maximum` requêtes par cycle (positions détenues d'abord, puis volume). Un échec ne bloque rien : le
        marché garde sa série précédente et, si elle devient trop ancienne, la décision revient aux bougies horaires."""
        now = self.clock.now_ms()
        n = 0
        for m in markets:
            if n >= maximum:
                break
            t = self.courts.get(m)
            if t is not None and not t.a_relire(now):
                continue
            if self.clock.now_ms() - getattr(self, "_cmd_last_ms", 0) >= COMMANDS_DURING_LONG_WORK_MS:
                await self._safe_commands()
            await self._prix_pendant_long_travail()
            limite = GL.CAPACITE if t is None else min(GL.CAPACITE, t.manquantes(now) + 2)
            n += 1
            self.requetes_courtes += 1
            try:
                rows = await self.rest.candles(m, GL.INTERVALLE, limit=limite)
            except Exception as e:  # noqa: BLE001
                self.erreurs_courtes += 1
                log.warning("bougies 5 min non relues (décision sur la série précédente ou horaire)",
                            extra={"data": {"market": m, "err": type(e).__name__}})
                continue
            if t is None:
                t = self.courts[m] = GL.TamponCourt()
            t.integrer(rows, self.clock.now_ms())

    def _serie_decision(self, mk: str, df: pd.DataFrame, now: int) -> tuple[pd.DataFrame | None, dict[str, Any]]:
        """Série de DÉCISION du marché : série horaire glissante à jour, ou None (bougies horaires seules) avec la
        raison. Jamais de bougie en formation ; une série courte en retard de plus de 2 pas n'est pas utilisée."""
        info: dict[str, Any] = {"cadence": self.cadence, "bougie_horaire_fin_ms": int(df.index[-1]) + INTERVAL_MS}
        if self.cadence != "glissante":
            info["serie"] = "horaire"
            return None, info
        t = self.courts.get(mk)
        fin = t.fin_ms() if t is not None else None
        if t is None or fin is None:
            info.update(serie="horaire", repli="bougies 5 min pas encore chargées")
            return None, info
        info["ancrage_ms"] = fin
        if fin + 2 * GL.PAS_MS <= now:
            info.update(serie="horaire", repli=f"bougies 5 min en retard ({(now - fin) // 1000} s)")
            return (self._serie_formation(mk, df, now, info) if self._formation else None), info
        # série et horizons recalculés seulement quand une bougie (5 min ou horaire) change : entre deux, la décision à
        # la minute relit la même série en mémoire (aucun recalcul, aucune requête)
        cle = (fin, int(df.index[-1]), len(df))
        cache = self._series.get(mk)
        if cache is None or cache[0] != cle:
            court = t.frame()
            cache = (cle, GL.serie_glissante(df, court), GL.horizons(court))
            self._series[mk] = cache
        dfs = cache[1]
        if dfs is None:
            info.update(serie="horaire", repli="historique 5 min trop court")
            return (self._serie_formation(mk, df, now, info) if self._formation else None), info
        info.update(serie="glissante", horizons=cache[2])
        if self._formation:
            # réévaluation immédiate : la dernière bougie se termine MAINTENANT (en formation) ; à défaut de minutes
            # réelles suffisantes, la série glissante clôturée est utilisée telle quelle
            dff = self._serie_formation(mk, dfs, now, info)
            if dff is not None:
                return dff, info
        return dfs, info

    def _serie_formation(self, mk: str, base: pd.DataFrame, now: int, info: dict[str, Any]) -> pd.DataFrame | None:
        """Série dont la DERNIÈRE bougie couvre l'heure qui se termine maintenant : minutes 1 min réelles du flux
        (clôturées) + minute EN FORMATION. Les bougies précédentes sont les bougies clôturées de `base` qui se terminent
        avant le début de cette heure (aucun recouvrement, aucune bougie future). Au moins 50 minutes réelles exigées ;
        sinon None (la décision garde la série clôturée)."""
        e = self.hf.marches.get(mk)
        if e is None or not e.minutes:
            info["formation"] = "aucune minute réelle reçue du flux"
            return None
        debut = now - INTERVAL_MS
        mins = [m for m in e.minutes if m.t + 60_000 > debut and m.t <= now]
        if len(mins) < 50:
            info["formation"] = f"seulement {len(mins)} minutes réelles sur la dernière heure (< 50)"
            return None
        px = self.reacteur.marches.get(mk)
        clo = px.px if px is not None and px.px else mins[-1].c
        barre = pd.DataFrame({"open": [mins[0].o], "high": [max(max(m.h for m in mins), clo)],
                              "low": [min(min(m.b for m in mins), clo)], "close": [clo],
                              "volume": [sum(m.v for m in mins)]}, index=pd.Index([debut], dtype="int64"))
        anc = base[base.index.to_numpy(dtype="int64") + INTERVAL_MS <= debut]
        info.update(serie="formation", bougie_en_formation={"debut_ms": debut, "fin_ms": now, "cloturee": False,
                                                            "minutes_reelles": len(mins),
                                                            "minute_en_cours": mins[-1].t + 60_000 > now})
        return pd.concat([anc[["open", "high", "low", "close", "volume"]], barre])

    async def refresh_fees(self) -> None:
        """Frais réels du compte (palier) : remplacent les hypothèses de configuration pour le RÉEL."""
        ex = self.real_exchange
        if ex is None or not getattr(ex, "has_credentials", True):
            return
        try:
            acc = await ex.account()
            fees = acc.get("fees", {})
            if fees.get("taker") and fees.get("maker"):
                taker, maker = D(fees["taker"]), D(fees["maker"])
                if self.real_exec is not None:
                    self.real_exec.taker_fee = taker
                self.db.kv_set("real_fees", {"taker": fmt(taker), "maker": fmt(maker), "ts": self.clock.now_ms()})
        except (BitvavoError, Exception) as e:  # noqa: BLE001
            log.warning("actualisation des frais impossible", extra={"data": {"err": repr(e)}})
        self.last_fee_refresh_ms = self.clock.now_ms()

    async def on_ws_event(self, msg: dict[str, Any]) -> None:
        """Événement privé order/fill : relecture REST immédiate (le REST reste la source de vérité)."""
        if msg.get("event") in ("order", "fill") and self.real_exec is not None:
            self.db.kv_set("ws_last_event", {"ts": self.clock.now_ms(), "event": msg.get("event")})
            await self.real_exec.refresh_open()

    async def on_ws_reconnect(self) -> None:
        """Après une coupure du flux : événements possiblement perdus -> suivi des ordres + réconciliation."""
        if self.real_exec is not None:
            await self.real_exec.refresh_open()
            if self.held_positions("real") or self.guardian.state == State.REAL:
                await self._reconcile_real()

    # ------------------------------------------------------------ portefeuille
    def _ledger(self, mode: str) -> Ledger:
        """Rejoue fills et flux externes dans l'ORDRE CHRONOLOGIQUE (un dépôt de crypto suivi d'une vente
        doit être appliqué avant la vente). Mis en cache tant qu'aucun fill/flux n'a changé (le rejeu complet
        à chaque appel croissait avec l'historique)."""
        sig = self.db.one("SELECT (SELECT COUNT(*) FROM fills WHERE mode=?) a, (SELECT COALESCE(MAX(rowid),0) FROM fills "
                          "WHERE mode=?) b, (SELECT COUNT(*)||'-'||COALESCE(SUM(identified),0)||'-'||"
                          "COALESCE(GROUP_CONCAT(value_eur),'') FROM external_flows WHERE mode=?) c", (mode, mode, mode))
        key = (mode, sig["a"], sig["b"], sig["c"]) if sig else None
        cache = getattr(self, "_ledger_cache", {})
        if key is not None and cache.get(mode, (None,))[0] == key:
            return copy.deepcopy(cache[mode][1])
        led = self._build_ledger(mode)
        cache[mode] = (key, copy.deepcopy(led))
        self._ledger_cache = cache
        return led

    def _build_ledger(self, mode: str) -> Ledger:
        led = Ledger(self.capital_initial() if mode == "simulation" else ZERO)
        events: list[tuple[int, int, Any]] = []
        for f in self.db.q("SELECT * FROM fills WHERE mode=?", (mode,)):
            events.append((int(f["ts"]), 1, Fill(f["ts"], f["market"], f["side"], D(f["amount"]), D(f["price"]),
                                                 D(f["fee"]), f["fee_currency"],
                                                 D(f["fee_eur"]) if f["fee_eur"] else None, f["id"])))
        for fl in self.db.q("SELECT * FROM external_flows WHERE mode=? AND identified=1", (mode,)):
            events.append((int(fl["ts"]), 0, ExternalFlow(fl["ts"], fl["kind"], fl["symbol"], D(fl["amount"]),
                                                          D(fl["value_eur"]))))
        for _, kind, ev in sorted(events, key=lambda e: (e[0], e[1])):
            if kind == 1:
                led.apply_fill(ev)
            else:
                led.apply_flow(ev)
        return led

    def prices_eur(self) -> dict[str, Decimal]:
        out: dict[str, Decimal] = {}
        for st in self.states.values():
            if st.info.quote == "EUR":
                px = st.best_bid or st.last_price
                if px:
                    out[st.info.base] = px
                    self._last_px[st.info.base] = px
        return out

    def _first_fill_ts(self, mode: str, market: str) -> int:
        r = self.db.one("SELECT MIN(ts) t FROM fills WHERE mode=? AND market=? AND side='buy'", (mode, market))
        return int(r["t"]) if r and r["t"] else self.clock.now_ms()

    def capital_initial(self) -> Decimal:
        """Capital fictif initial de la simulation : celui du nouveau départ enregistré (PATCH 22), sinon le réglage."""
        return capital_depart(self.db, self.s.initial_capital_eur)

    def held_positions(self, mode: str) -> dict[str, HeldPosition]:
        led = self._ledger(mode)
        meta = self._kv_get(f"position_meta_{mode}", {}, mode)
        excluded = set(self._kv_get("real_excluded_symbols", [], "real")) if mode == "real" else set()
        out = {}
        figer = False
        for sym, p in led.s.positions.items():
            mk = f"{sym}-EUR"
            m = self.markets.get(mk)
            if p.qty <= 0 or sym in excluded:
                continue
            md = meta.get(mk, {})
            # méta absente (crash, position importée) : jamais de « durée max » ni de stop nul par défaut
            entry_ts = int(md.get("entry_ts") or self._first_fill_ts(mode, mk))
            stop = D(md.get("stop") or "0")
            fige = self._stops_figes.get((mode, mk))
            if stop <= 0 and fige is not None:
                stop = fige[1]                    # PATCH 16 : stop reconstitué déjà figé, jamais recalculé à la baisse
            if stop > 0 and md.get("stop") and (mode, mk) in self._stops_figes:
                self._stops_figes.pop((mode, mk), None)
            if stop <= 0 and mk in self.candles and m is not None:
                df = self.candles[mk]
                a = float(ind.atr(df["high"].to_numpy(float), df["low"].to_numpy(float), df["close"].to_numpy(float))[-1])
                stop = D(str(max(0.0, float(df["close"].iloc[-1]) - 2.5 * a)))
                if stop > 0:
                    # PATCH 16 (P0) : stop RECONSTITUÉ figé dès sa première détermination. Avant, il était recalculé à
                    # chaque appel depuis la dernière clôture et pouvait donc BAISSER d'un cycle à l'autre (protection
                    # abaissée involontairement). Il peut ensuite être relevé, jamais abaissé.
                    meta[mk] = {**md, "entry_ts": entry_ts, "strategy": md.get("strategy", "?"), "stop": str(stop),
                                "stop_origine": "reconstitué (méta absente)"}
                    self._stops_figes[(mode, mk)] = (p.qty, stop)
                    figer = True
            out[mk] = HeldPosition(mk, p.qty, p.avg_cost, entry_ts, md.get("strategy", "?"), stop,
                                   int((self.clock.now_ms() - entry_ts) // INTERVAL_MS))
        for cle in [k for k in self._stops_figes if k[0] == mode and k[1] not in out]:
            self._stops_figes.pop(cle, None)    # position soldée : son stop reconstitué ne sert plus
        if figer and not self.writes_suspended:
            try:
                self._kv_set(f"position_meta_{mode}", meta, mode)
            except Exception:  # noqa: BLE001 — l'écriture échouée sera retentée au prochain appel
                log.warning("stop reconstitué non enregistré", extra={"data": {"mode": mode}})
        return out

    # ------------------------------------------------------------ commandes de contrôle (depuis l'API)
    async def _safe_commands(self) -> None:
        try:
            await self.process_commands()
        except Exception as e:  # noqa: BLE001
            log.error("canal de commandes : échec isolé", extra={"data": {"err": repr(e)[:200]}})
            self.notifier.notify("securite", f"Canal de commandes en échec ({type(e).__name__}) : positions gérées, "
                                 "canal SSH disponible", dedup_key=f"canal-err-{self.clock.now_ms() // 3_600_000}")

    async def process_commands(self) -> None:
        """Commandes déposées par l'API dans `commandes.db` (lecture SEULE, contenu non fiable). La prise se fait
        dans le journal de la base du MOTEUR (INSERT OR IGNORE sur l'identifiant) : une commande n'est exécutée
        qu'une fois, même si l'API la remet « pending », la ré-insère ou si deux boucles la lisent."""
        now = self.clock.now_ms()
        processed = 0
        av_since = now - ALWAYS_VALID_MAX_AGE_MS
        taken = {r["id"] for r in self.db.q("SELECT id FROM control_commands WHERE ts >= ? OR command='emergency_stop'",
                                            (min(av_since, now - COMMAND_SCAN_MS),))}
        self._cmd_last_ms = now
        cands = self.inbox.candidates(now - COMMAND_SCAN_MS, ALWAYS_VALID_COMMANDS, taken=taken, always_valid_since=av_since,
                                      limit=MAX_NEW_PER_CYCLE + 1)
        # PATCH 6 : réglages répétés (profil, filtres) — seule la DERNIÈRE demande compte ; les précédentes sont
        # journalisées « remplacées » sans être exécutées (elles ne consomment plus le quota du cycle)
        remplacees: list[dict[str, Any]] = []
        dernier: dict[str, dict[str, Any]] = {}
        for x in cands:
            if x["command"] in COALESCED_COMMANDS:
                prev = dernier.get(x["command"])
                if prev is not None and prev["ts"] <= x["ts"]:
                    remplacees.append(prev)
                elif prev is not None:
                    remplacees.append(x)
                    continue
                dernier[x["command"]] = x
        rid = {x["id"] for x in remplacees}
        cands = [x for x in cands if x["id"] not in rid]
        for x in remplacees:
            with self.db.tx() as cx:
                digest = "sha256:" + hashlib.sha256((x["payload"] or "").encode()).hexdigest()
                cx.execute("INSERT OR IGNORE INTO control_commands(id,ts,command,payload,status,processed_ms,result) "
                           "VALUES(?,?,?,?,'done',?,?)", (x["id"], x["ts"], x["command"], digest, now, json.dumps(
                               {"ok": False, "reasons": ["remplacée par une demande plus récente du même réglage"]},
                               ensure_ascii=False)))
        if len(cands) > MAX_NEW_PER_CYCLE:
            # VRAIE saturation seulement : il reste des commandes au-delà du quota de ce cycle
            self.notifier.notify("securite", "Canal de commandes saturé : au plus quelques commandes prises par cycle "
                                 "(arrêt d'urgence prioritaire ; canal SSH disponible)", dedup_key=f"canal-{now // 3_600_000}")
        cands = cands[:MAX_NEW_PER_CYCLE]
        if now - getattr(self, "_cmd_purge_ms", 0) > 3_600_000:
            self._cmd_purge_ms = now
            self.db.exec("DELETE FROM control_commands WHERE ts < ? AND status='done' AND command != 'emergency_stop'", (now - COMMAND_JOURNAL_RETENTION_MS,))
        for cmd in cands:
            # marquage « processing » AVANT exécution : en cas de crash, la commande n'est pas rejouée ;
            # prise atomique : si une autre boucle/instance l'a déjà prise, elle n'est jamais exécutée deux fois
            with self.db.tx() as cx:
                # journal du moteur : empreinte de la charge utile seulement (borne la croissance du disque)
                digest = "sha256:" + hashlib.sha256((cmd["payload"] or "").encode()).hexdigest()
                got = cx.execute("INSERT OR IGNORE INTO control_commands(id,ts,command,payload,status) "
                                 "VALUES(?,?,?,?,'processing')",
                                 (cmd["id"], cmd["ts"], cmd["command"], digest)).rowcount
            if got != 1:
                continue
            processed += 1
            c = cmd["command"]
            res: dict[str, Any]
            try:
                payload = json.loads(cmd["payload"] or "{}")
                if not isinstance(payload, dict):
                    raise ValueError("charge utile invalide")
            except ValueError:
                payload = None
            actor = str(payload.get("actor", "owner"))[:32] if payload else "owner"
            try:
                if payload is None:
                    res = {"ok": False, "reasons": ["charge utile invalide ou trop volumineuse"]}
                elif c not in KNOWN_COMMANDS:
                    res = {"ok": False, "reasons": ["commande inconnue"]}
                elif c not in ALWAYS_VALID_COMMANDS and int(cmd["ts"]) > now + COMMAND_FUTURE_TOLERANCE_MS:
                    res = {"ok": False, "reasons": ["commande datée du futur : refusée"]}
                elif c not in ALWAYS_VALID_COMMANDS and now - int(cmd["ts"]) > COMMAND_TTL_MS:
                    res = {"ok": False, "reasons": ["commande expirée (non traitée dans les 10 minutes)"]}
                elif c == "pause":
                    self.guardian.pause(actor, payload.get("reason", "pause manuelle"))
                    res = {"ok": True}
                elif c == "emergency_stop":
                    self.guardian.emergency_stop(actor)
                    res = {"ok": True, "note": "nouvelles entrées bloquées ; positions et protections conservées"}
                elif c == "resume":
                    to_real = self.guardian.resume_state == State.REAL
                    sticky = bool(self.store is not None and self.store.get("falsification"))
                    why = self._verify_signed("resume_real", payload) if (to_real or sticky) else None
                    if why is not None:
                        # reprise vers le RÉEL = réactivation : signature du propriétaire exigée (une API
                        # compromise ne peut pas réarmer le réel après un arrêt d'urgence)
                        res = {"ok": False, "needs_signature": "resume_real",
                               "reasons": [f"reprise vers le mode réel : {why}"]}
                    else:
                        v = self.guardian.resume(actor, await self.preflight(for_real=to_real),
                                                 expected_target=State.REAL if to_real else self.guardian.resume_state)
                        res = {"ok": v.allowed, "reasons": v.reasons}
                        if v.allowed and sticky and self.store is not None:
                            self.store.set("falsification", None)  # levée par une reprise SIGNÉE seulement
                elif c == "activate_real":
                    why = self._verify_signed(c, payload)
                    signed = payload.get("sig_fields") or {}
                    pf = await self.preflight(for_real=True)
                    # seuls les champs SIGNÉS par le propriétaire comptent (pas ceux ajoutés par l'API)
                    pf.update({k: bool(signed.get(k)) for k in ("declare_retrait_desactive", "declare_ip_fixe",
                                                                "declare_2fa", "accepte_risque_perte_totale")})
                    pf["commande_signee_par_le_proprietaire"] = why is None
                    v = self.guardian.activate_real(actor, str(signed.get("confirmation", "")),
                                                    bool(payload.get("password_ok")) and why is None, pf)
                    res = {"ok": v.allowed, "reasons": v.reasons + ([why] if why else [])}
                    if v.allowed:
                        self.notifier.notify("incident", "MODE RÉEL ACTIVÉ par le propriétaire", dedup_key=new_id())
                elif c == "deactivate_real":
                    self.guardian.deactivate_real(actor)
                    res = {"ok": True, "note": "plus d'entrée réelle ; positions réelles restantes toujours protégées"}
                elif c == "liquidation_estimate":
                    res = {"ok": True, "estimate": self.liquidation_estimate()}
                elif c == "liquidation_confirm":
                    res = await self.liquidate(payload)
                elif c == "ack_flow":
                    res = self.ack_flow(str(payload["flow_id"]), str(payload.get("note", "rapproché manuellement"))[:500],
                                        payload)
                elif c == "update_request":
                    res = self.update_request(payload)
                elif c in ("passkey_enroll", "passkey_revoke", "passkey_test", "signature_test"):
                    res = self.passkey_command(c, payload)
                elif c == "set_profile":
                    res = self.set_profile(payload.get("profil"), actor)
                elif c == "add_sim_capital":
                    res = self.add_sim_capital(payload.get("montant"), actor)
                elif c == "set_filters":
                    res = self.set_filters(payload.get("filtres"), actor)
                elif c == "set_radar_mode":
                    res = self.set_radar_mode(payload.get("mode"), actor)
                elif c == "set_baleines_mode":
                    res = self.set_baleines_mode(payload.get("mode"), actor)
                elif c == "set_experimental":
                    res = self.set_experimental(payload.get("actif"), actor, payload.get("autorisation"))
                elif c == "set_exploration":
                    res = self.set_exploration(payload.get("actif"), actor)
                else:
                    res = {"ok": False, "reasons": ["commande inconnue"]}
            except Exception as e:  # noqa: BLE001
                res = {"ok": False, "reasons": [f"{type(e).__name__}: {e}"]}
            self.db.exec("UPDATE control_commands SET status='done', processed_ms=?, result=? WHERE id=?",
                         (self.clock.now_ms(), json.dumps(res, default=str, ensure_ascii=False), cmd["id"]))
        if processed:
            self.publish_display(force=True)  # résultat visible sans attendre le prochain instantané

    def publish_display(self, force: bool = False) -> None:
        """Copie d'affichage pour l'API. Un échec (disque plein…) ne doit jamais bloquer le moteur.
        Disque critique (D10) : la copie complète n'est republiée qu'une fois toutes les 5 min (ou sur commande),
        pour préserver la réserve des écritures critiques."""
        if self.writes_suspended and not force:
            now = self.clock.now_ms()
            if now - self._display_crit_ms < 300_000:
                return
            self._display_crit_ms = now
        try:
            self.display.publish(force=force)
        except Exception as e:  # noqa: BLE001
            log.warning("publication de l'affichage impossible", extra={"data": {"err": repr(e)}})

    def _verify_signed(self, command: str, payload: dict[str, Any]) -> str | None:
        from .core.command_sig import verify

        used = self.store.get("used_command_nonces", []) if self.store else self.db.kv_get("used_command_nonces", [])
        why = verify(self.command_key, command, payload, self.clock.now_ms(), set(used),
                     not_before_ms=self.guardian.revoked_ms)
        if why is None:
            used = (used + [payload["sig_nonce"]])[-2000:]
            if self.store:
                self.store.set("used_command_nonces", used)
            else:
                self.db.kv_set("used_command_nonces", used, self.clock.now_ms())
        return why

    # ------------------------------------------------------------ PATCH 14.2 : clés d'accès (Face ID)
    def _passkey_cfg(self) -> tuple[str, str]:
        """(RP ID, origine attendue) : le domaine de la PWA (NELYQOR_DOMAIN), jamais une valeur fournie par l'API."""
        dom = (os.environ.get("NELYQOR_DOMAIN") or "").strip().lower()
        return dom, (os.environ.get("NELYQOR_PASSKEY_ORIGIN") or (f"https://{dom}" if dom else "")).strip()

    def _used_nonces(self) -> list[str]:
        return list(self.store.get("used_command_nonces", []) if self.store else self.db.kv_get("used_command_nonces", []))

    def _consume_nonce(self, nonce: str) -> None:
        used = (self._used_nonces() + [nonce])[-2000:]
        if self.store:
            self.store.set("used_command_nonces", used)
        else:
            self.db.kv_set("used_command_nonces", used, self.clock.now_ms())

    def _verify_passkey(self, payload: dict[str, Any], actions: set[str]) -> tuple[str | None, dict[str, Any]]:
        """Vérification INDÉPENDANTE (moteur) d'une autorisation Face ID : clé inscrite par la phrase du propriétaire,
        défi lié à l'action et au commit, origine, RP ID, vérification de l'utilisateur, signature, anti-rejeu."""
        from .core.passkey import _d, verifier_assertion

        pk = _d(payload.get("passkey"))
        rp, origine = self._passkey_cfg()
        reg = list(self.db.kv_get("passkeys", []) or [])
        why, e, compteur = verifier_assertion(reg, pk.get("autorisation"), pk.get("assertion"), cle_hmac=self.command_key,
                                              rp_id=rp, origine=origine, now_ms=self.clock.now_ms(),
                                              nonces_utilises=set(self._used_nonces()), actions=actions,
                                              not_before_ms=self.guardian.revoked_ms)
        if why is None and e is not None:
            self._consume_nonce(str(pk["autorisation"]["nonce"]))
            e.update(sign_count=compteur, utilisee_ms=self.clock.now_ms())
            self.db.kv_set("passkeys", reg, self.clock.now_ms())
        return why, _d(pk.get("autorisation"))

    def passkey_command(self, c: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Inscription (phrase de signature + mot de passe et code revérifiés par l'API), révocation (Face ID d'une
        autre clé ou phrase de signature), essai de bout en bout, et essai de la phrase de signature. Aucun effet sur
        le trading, les portefeuilles ou l'apprentissage."""
        from .core.passkey import ENROLL, MAX_CLES, champs_inscription, unb64u

        now = self.clock.now_ms()
        reg = list(self.db.kv_get("passkeys", []) or [])
        rp, _ = self._passkey_cfg()
        if c == "signature_test":
            why = self._verify_signed("signature_test", payload)
            return {"ok": why is None, "reasons": [why] if why else [],
                    "note": "phrase de signature correcte : le moteur reconnaît votre signature" if why is None else None}
        if c == "passkey_test":
            why, _a = self._verify_passkey(payload, {"verification"})
            return {"ok": why is None, "reasons": [why] if why else [],
                    "note": "Face ID vérifié de bout en bout par le moteur (aucune action effectuée)" if why is None else None}
        if c == "passkey_enroll":
            if not rp:
                return {"ok": False, "reasons": ["domaine non configuré (NELYQOR_DOMAIN) : clés d'accès indisponibles"]}
            if not payload.get("password_ok"):
                return {"ok": False, "reasons": ["mot de passe et code à 6 chiffres requis pour ajouter une clé d'accès"]}
            cid, pub, nom = str(payload.get("credential_id") or ""), str(payload.get("cle_publique") or ""), str(payload.get("nom") or "")[:40]
            try:
                attendu = champs_inscription(cid, pub, nom, rp)
                ok_cle = len(unb64u(pub)) == 65 and unb64u(pub)[0] == 4 and 16 <= len(unb64u(cid)) <= 255
            except ValueError:
                ok_cle = False
            if not ok_cle:
                return {"ok": False, "reasons": ["clé publique ou identifiant de clé invalide (ES256 attendu)"]}
            if (payload.get("sig_fields") or {}) != attendu:
                return {"ok": False, "reasons": ["la clé signée par la phrase ne correspond pas à la clé transmise : refus"]}
            why = self._verify_signed(ENROLL, payload)
            if why is not None:
                return {"ok": False, "reasons": [f"phrase de signature : {why}"]}
            actives = [x for x in reg if not x.get("revoquee_ms")]
            if any(x.get("id") == cid for x in reg):
                return {"ok": False, "reasons": ["cette clé d'accès est déjà inscrite"]}
            if len(actives) >= MAX_CLES:
                return {"ok": False, "reasons": [f"{MAX_CLES} clés actives au plus : révoquez-en une d'abord"]}
            reg.append({"id": cid, "cle_publique": pub, "nom": nom or "iPhone", "cree_ms": now, "revoquee_ms": None,
                        "sign_count": 0, "utilisee_ms": None,
                        "inscription": {k: payload.get(k) for k in ("signature", "sig_ts", "sig_nonce", "sig_fields")}})
            self.db.kv_set("passkeys", reg, now)
            self.notifier.notify("securite", f"Nouvelle clé d'accès Face ID ajoutée : {nom or 'iPhone'}", dedup_key=f"pk-{cid[:16]}")
            return {"ok": True, "note": "clé d'accès ajoutée : vérifiée par le moteur et l'agent de mise à jour"}
        # passkey_revoke : Face ID (n'importe quelle clé active, y compris celle révoquée) ou phrase de signature
        cible = str(payload.get("cible") or "")
        if not any(x.get("id") == cible for x in reg):
            return {"ok": False, "reasons": ["clé d'accès introuvable"]}
        if isinstance(payload.get("passkey"), dict):
            why, a = self._verify_passkey(payload, {"revoquer_cle"})
            if why is None and a.get("cible") != cible:
                why = "l'autorisation Face ID porte sur une autre clé"
        elif not payload.get("password_ok"):
            why = "mot de passe et code à 6 chiffres requis (ou Face ID)"
        else:
            why = self._verify_signed("passkey_revoke", payload)
            if why is None and (payload.get("sig_fields") or {}).get("cible") != cible:
                why = "la signature porte sur une autre clé"
        if why is not None:
            return {"ok": False, "reasons": [why]}
        for x in reg:
            if x.get("id") == cible and not x.get("revoquee_ms"):
                x["revoquee_ms"] = now
        self.db.kv_set("passkeys", reg, now)
        self.notifier.notify("securite", "Clé d'accès Face ID révoquée", dedup_key=f"pkr-{cible[:16]}-{now}")
        return {"ok": True, "note": "clé révoquée : elle ne peut plus autoriser aucune action (moteur et agent)"}

    # ------------------------------------------------------------ PATCH 14 : analyse haute fréquence (chaque seconde)
    def hf_transaction(self, mk: str, ts: int, px: float, q: float, cote: str) -> None:
        """Transaction publique reçue par le WebSocket (O(1)) ; ne lève jamais."""
        try:
            self.hf.etat(mk).transaction(ts, px, q, cote)
            self.hf_recus += 1
            if self.reactivite == "evenementielle":
                t0 = time.perf_counter()
                recu = self.clock.now_ms()
                ev = self.reacteur.transaction(mk, ts, px, q, recu)
                if ts and recu >= ts:
                    self.lat_reseau_ms.append(float(recu - ts))
                if ev is not None:
                    ev["_t0"] = t0
                    self._signaler(mk, ev)
            self.baleines.transaction(mk, ts, px, q, cote)
            if self.anticipation is not None and self.evenementiel is not None and mk in self.evenementiel.surveillance:
                self.anticipation.transaction(mk, ts, px, q, cote)
        except Exception:  # noqa: BLE001
            log.warning("transaction WebSocket ignorée", extra={"data": {"market": mk}})

    async def hf_seconde(self) -> dict[str, Any]:
        """Une seconde d'analyse : carnet WebSocket -> photographie par marché -> stratégie événementielle (observation
        ou simulation) -> surveillance des positions détenues. AUCUN ordre n'est passé ici : une position détenue qui
        franchit son stop est signalée à la boucle principale, qui la traite au cycle suivant (≤ 5 s)."""
        now = self.clock.now_ms()
        feed = self.ws_feed
        if feed is not None:
            for mk, mf in list(feed.markets.items()):
                if mf.resync_pending or not mf.last_received_ms:
                    continue
                e = self.hf.etat(mk)
                if e.maj_ms == mf.last_received_ms:
                    continue
                bids = [(float(p), float(q)) for p, q in mf.book.levels("bids", 50)]
                asks = [(float(p), float(q)) for p, q in mf.book.levels("asks", 50)]
                e.carnet(bids, asks, mf.last_received_ms, mf.last_exchange_ms or None)
                try:
                    self.baleines.carnet(mk, bids, asks, mf.last_received_ms)
                except Exception:  # noqa: BLE001 — observation : jamais bloquante
                    log.warning("carnet ignoré par la surveillance des baleines", extra={"data": {"market": mk}})
            for mk in list(self.hf.marches):
                if mk not in feed.markets:
                    self.hf.marches.pop(mk, None)
        photos = self.hf.seconde(now)
        try:
            self.baleines.seconde(now)
        except Exception:  # noqa: BLE001 — observation : jamais bloquante
            log.warning("seconde ignorée par la surveillance des baleines")
        if self.evenementiel is not None:
            self.evenementiel.seconde(photos, now)
            if self.anticipation is not None:
                try:
                    self.anticipation.seconde(now, {} if self.evenementiel.mode == "arret" else self.evenementiel.surveillance)
                except Exception:  # noqa: BLE001 — observation : jamais bloquante
                    log.warning("observation des entrées anticipées ignorée")
        suivies: dict[str, tuple[float, float, float, str]] = {}
        for mode in ("simulation",) + (("real",) if self.real_exec is not None else ()):
            for mk, h in self.held_positions(mode).items():
                ph = photos.get(mk)
                suivies[f"{mode}|{mk}"] = (float(h.avg_cost), float(h.qty), float(h.stop), h.strategy)
                if ph and h.stop > 0 and ph["bid"] <= float(h.stop):
                    self._remplis_hors_cycle = True  # revue immédiate des positions par la boucle principale
                    self.reveiller()                 # V2026.12 : la boucle principale repart AUSSITÔT (≤ 1 s)
        self.marquer_changements()           # PATCH 23 (complément) : positions et marchés dont le prix a bougé
        if self.sorties_dynamiques is not None:
            try:  # toutes les positions, toutes stratégies ; aucune vente, aucun stop modifié (observation)
                self.sorties_dynamiques.seconde(now, suivies, photos)
            except Exception:  # noqa: BLE001
                log.warning("observation des sorties dynamiques ignorée")
        if self.adaptatif is not None:
            try:
                vols = {m: float(st.quote_volume_24h or 0) for m, st in self.states.items()}
                self.adaptatif.seconde(now, self.hf.marches, photos, vols)
            except Exception:  # noqa: BLE001 — observation : jamais bloquante
                log.warning("observation du trading adaptatif ignorée")
        return photos

    # ------------------------------------------------------------ PATCH 14 : stratégie événementielle et radar
    def _init_evenementiel(self) -> None:
        from .strategies.evenementiel import MODES, StrategieEvenementielle

        def journal(o: dict[str, Any]) -> None:
            from .strategies.evenementiel import ligne_journal
            try:
                self.db.exec("INSERT OR REPLACE INTO opportunites(id,ts,marche,origine,statut,mode,score,conditions,raisons,"
                             "prix_entree,prix_sortie,quantite,frais_eur,resultat_eur,execution,maj_ms) "
                             "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", ligne_journal(o))
            except Exception:  # noqa: BLE001 — journal d'apprentissage : jamais bloquant
                log.warning("opportunité non journalisée")

        def notif(titre: str, msg: str, cle: str) -> None:
            self.notifier.notify("opportunite", f"{titre} — {msg}", dedup_key=cle)
        mode = str((self.db.kv_get("radar_mode") or {}).get("mode") or "observation")
        self.evenementiel = StrategieEvenementielle(journal, notif, mode if mode in MODES else "observation")
        from .strategies.anticipation import ObservateurAnticipation
        self.anticipation = ObservateurAnticipation(journal)  # aucun ordre, aucun portefeuille : exécutions virtuelles
        from .execution.sortie_dynamique import ObservateurSorties
        self.sorties_dynamiques = ObservateurSorties(journal)  # sorties dynamiques : OBSERVATION avant toute activation
        # PATCH 15 : portefeuilles adaptatifs 100 € et 500 € SUPPRIMÉS à la demande du propriétaire. L'observateur n'est
        # plus démarré ; son code reste dans le dépôt (reproductible) et tout son état est ARCHIVÉ (kv archive_adaptatifs,
        # journal des décisions, table apprentissage) : aucune connaissance perdue, aucun euro virtuel transféré.
        self.adaptatif = None
        if ADAPTATIFS_ACTIFS:
            from .strategies.adaptatif_direct import ObservateurAdaptatif
            self.adaptatif = ObservateurAdaptatif(journal)  # trading adaptatif : OBSERVATION, aucun ordre
        else:
            self._archiver_adaptatifs()
        try:  # apprentissage PERSISTANT : résultats (table apprentissage) et état (kv) restaurés après redémarrage
            from .strategies import persistance
            bilan = persistance.restaurer(self.db, self.adaptatif, self.sorties_dynamiques, self.anticipation)
            if self.adaptatif is not None:
                ad = self.adaptatif
                ad.apprentissage.enregistrer = lambda ident, cle, net, det: persistance.enregistrer(
                    self.db, "adaptatif", ident, cle, det.get("marche"), self.clock.now_ms(), net, det)
            log.info("apprentissage restauré", extra={"data": bilan})
        except Exception:  # noqa: BLE001 — jamais bloquant : l'observation repart alors de zéro
            log.warning("apprentissage non restauré")
        try:  # reprise après redémarrage : positions virtuelles / suivies et historique de la stratégie
            from .strategies.evenementiel import PositionEv
            e = self.db.kv_get("evenementiel_etat") or {}
            self.evenementiel.positions = {m: PositionEv(**p) for m, p in (e.get("positions") or {}).items()}
            self.evenementiel.clos = list(e.get("clos") or [])
            self.evenementiel.surveillance = dict(e.get("surveillance") or {})
        except Exception:  # noqa: BLE001
            log.warning("état de la stratégie événementielle non restauré")

    def _archiver_adaptatifs(self) -> bool:
        """PATCH 15 : archive UNIQUE des portefeuilles adaptatifs arrêtés (état complet, journal, positions virtuelles
        figées, dernières valeurs, historique des valeurs, résumé de l'apprentissage). L'archive n'est déclarée réussie
        qu'après RELECTURE et comparaison ; les données d'origine ne sont jamais effacées. En cas d'échec : statut
        « echec » publié, alerte, nouvelle tentative au cycle suivant. Ne touche jamais au portefeuille principal."""
        statut = self.db.kv_get("archive_adaptatifs_statut") or {}
        if statut.get("statut") == "reussi":
            return True
        now = self.clock.now_ms()
        try:
            etat = (self.db.kv_get("observateurs_etat") or {}).get("adaptatif")
            hf = getattr(self, "_hf_adaptatif_conserve", None) or (self.db.kv_get("haute_frequence") or {}).get("adaptatif")
            self._hf_adaptatif_conserve = hf          # republié tel quel tant que l'archive n'est pas confirmée
            if not etat and not hf:
                self.db.kv_set("archive_adaptatifs_statut", {"statut": "sans_objet", "ts": now,
                                                              "note": "aucune donnée des portefeuilles adaptatifs"}, now)
                return True
            existante = self.db.kv_get("archive_adaptatifs")
            if not existante:
                app = [dict(r) for r in self.db.q(
                    "SELECT cle, COUNT(*) n, AVG(resultat) moyenne_nette, SUM(resultat > 0) gagnants, MIN(ts) premier_ms, "
                    "MAX(ts) dernier_ms FROM apprentissage WHERE source='adaptatif' GROUP BY cle ORDER BY n DESC")]
                self.db.kv_set("archive_adaptatifs", {
                    "arrete_ms": now, "raison": "PATCH 15 : portefeuilles adaptatifs supprimés à la demande du propriétaire",
                    "etat": etat, "derniere_publication": hf, "courbes": self.db.kv_get("adaptatif_courbes"),
                    "apprentissage": app, "resultats_apprentissage": sum(int(x["n"]) for x in app),
                    "note": "portefeuilles VIRTUELS : positions figées à l'arrêt (jamais vendues ni transférées) ; aucun "
                            "euro virtuel n'a été versé au portefeuille principal"}, now)
            relu = self.db.kv_get("archive_adaptatifs") or {}
            ligne = self.db.one("SELECT COUNT(*) n FROM apprentissage WHERE source='adaptatif'")
            n_app = int(ligne["n"]) if ligne else 0
            if (relu.get("etat") != etat and etat is not None) or (hf is not None and relu.get("derniere_publication") != hf) \
                    or int(relu.get("resultats_apprentissage", n_app)) > n_app:
                raise RuntimeError("relecture de l'archive différente des données d'origine")
            self.db.kv_set("archive_adaptatifs_statut", {"statut": "reussi", "ts": now, "arrete_ms": relu.get("arrete_ms"),
                                                          "resultats_apprentissage": n_app}, now)
            self._hf_adaptatif_conserve = None
            log.info("portefeuilles adaptatifs archivés et vérifiés", extra={"data": {"apprentissage": n_app}})
            return True
        except Exception as e:  # noqa: BLE001 — jamais bloquant ; données d'origine conservées, nouvelle tentative
            n = int(statut.get("tentatives", 0)) + 1
            try:
                self.db.kv_set("archive_adaptatifs_statut", {"statut": "echec", "ts": now, "tentatives": n,
                                                              "erreur": f"{type(e).__name__} : {str(e)[:160]}"}, now)
                if n == 1 and getattr(self, "notifier", None) is not None:
                    self.notifier.notify("incident", "Archivage des portefeuilles adaptatifs en échec : données d'origine "
                                         "conservées, nouvelle tentative automatique", dedup_key="archive-adaptatifs-echec")
            except Exception:  # noqa: BLE001 — notification seulement : l'échec reste journalisé ci-dessous
                log.warning("notification de l'échec d'archivage impossible", exc_info=True)
            log.warning("archivage des portefeuilles adaptatifs en échec (nouvelle tentative)", exc_info=True)
            return False

    def sauver_apprentissage(self) -> None:
        """Instantané des observateurs (portefeuilles virtuels, positions suivies) + résultats terminés, dédupliqués."""
        try:
            from .strategies import persistance
            persistance.sauver(self.db, self.clock.now_ms(), self.adaptatif, self.sorties_dynamiques, self.anticipation)
        except Exception:  # noqa: BLE001 — jamais bloquant
            log.warning("apprentissage non sauvegardé")
        if self.adaptatif is None and (self.db.kv_get("archive_adaptatifs_statut") or {}).get("statut") == "echec":
            self._archiver_adaptatifs()               # PATCH 15 : nouvelle tentative tant que l'archive n'est pas vérifiée

    def sauver_evenementiel(self) -> None:
        from dataclasses import asdict
        ev = self.evenementiel
        if ev is None:
            return
        self.db.kv_set("evenementiel_etat", {"positions": {m: asdict(p) for m, p in ev.positions.items()},
                                             "clos": ev.clos[-500:], "surveillance": ev.surveillance}, self.clock.now_ms())

    def set_radar_mode(self, mode: Any, actor: str = "owner") -> dict[str, Any]:
        """Mode de la stratégie événementielle : observation (défaut), simulation (portefeuille FICTIF) ou arrêt.
        Le réel n'est pas une valeur acceptée."""
        mode = str(mode or "")
        if mode not in ("observation", "simulation", "arret"):
            return {"ok": False, "reasons": ["mode inconnu (observation, simulation ou arret) ; le réel n'est pas possible ici"]}
        now = self.clock.now_ms()
        self.db.kv_set("radar_mode", {"mode": mode, "depuis_ms": now, "par": actor}, now)
        if self.evenementiel is not None:
            self.evenementiel.mode = mode
        self.db.exec("INSERT INTO audit(ts,actor,action,details) VALUES(?,?,?,?)",
                     (now, actor, "mode stratégie événementielle", json.dumps({"mode": mode})))
        return {"ok": True, "note": f"stratégie événementielle : mode {mode}"}

    def set_baleines_mode(self, mode: Any, actor: str = "owner") -> dict[str, Any]:
        """PATCH 21 — mode de la surveillance des baleines : observation (défaut), filtre_simulation (peut seulement REFUSER
        un achat de la SIMULATION sur un marché en distribution) ou arrêt. Aucun mode n'agit sur le réel."""
        from .baleines.surveillance import MODES
        mode = str(mode or "")
        if mode not in MODES:
            return {"ok": False, "reasons": ["mode inconnu (observation, filtre_simulation ou arret) ; aucun effet sur le "
                                             "réel n'est possible"]}
        now = self.clock.now_ms()
        self.db.kv_set("baleines_mode", {"mode": mode, "depuis_ms": now, "par": actor}, now)
        self.baleines.mode = mode
        self.db.exec("INSERT INTO audit(ts,actor,action,details) VALUES(?,?,?,?)",
                     (now, actor, "mode surveillance des baleines", json.dumps({"mode": mode})))
        return {"ok": True, "note": f"surveillance des baleines : mode {mode}"}

    def maj_surveillance(self) -> None:
        """Surveillance renforcée : nouvelles cotations Bitvavo détectées par le moteur lui-même via l'API Bitvavo (marché
        apparu après la mise en service, < 72 h). Ne lève jamais."""
        ev = self.evenementiel
        if ev is None:
            return
        now = self.clock.now_ms()
        try:
            ref = self.db.kv_get("marches_reference_ms")
            if not ref:
                self.db.kv_set("marches_reference_ms", now, now)  # marchés déjà cotés à la mise en service : pas « nouveaux »
                ref = now
            ev.capital = float(self._ledger("simulation").value_eur(self.prices_eur()))
            for r in self.db.q("SELECT market, first_seen_ms FROM markets WHERE first_seen_ms > ? AND first_seen_ms > ? "
                               "AND delisted_ms IS NULL", (int(ref) + 60_000, now - 72 * 3_600_000)):
                st = self.states.get(r["market"])
                if st is not None and st.info.is_trading and r["market"] not in ev.surveillance:
                    ev.surveiller(r["market"], "nouvelle cotation sur Bitvavo", "API Bitvavo (liste des marchés)",
                                  int(r["first_seen_ms"]) + 72 * 3_600_000)
                    self.notifier.notify("opportunite", f"Nouvelle cotation sur Bitvavo : {r['market']} (surveillance renforcée)",
                                         dedup_key=f"cotation-{r['market']}")
            # Les annonces de l'Opportunity Radar (service des actualités) ne sont PAS lues par le moteur : règle du
            # propriétaire « ne pas connecter les actualités aux décisions actives sans validation préalable ».
        except Exception:  # noqa: BLE001
            log.warning("surveillance renforcée non mise à jour")

    async def executer_evenementiel(self) -> None:
        """Mode « simulation » seulement : ordres de la stratégie événementielle exécutés dans le portefeuille FICTIF,
        par l'exécuteur papier (Guardian, minimums, protections). Jamais vers le réel."""
        ev = self.evenementiel
        if ev is None or not ev.ordres or self.paper_exec is None:
            return
        ordres, ev.ordres = ev.ordres, []
        if ev.mode != "simulation":
            return
        ex = self.paper_exec
        led = self._ledger("simulation")
        px = self.prices_eur()
        equity, cash = led.value_eur(px), led.s.cash.get("EUR", ZERO)
        achats_en_soumission = {o["marche"]: o["projet"] for o in ordres if o["cote"] == "buy"}
        ev.achats_en_soumission.update(achats_en_soumission)
        nouvelles_sorties = {o["marche"] for o in ordres if o["cote"] == "sell"} - ev.sorties_en_soumission
        ev.sorties_en_soumission.update(nouvelles_sorties)
        try:
            for o in ordres:
                mk = o["marche"]
                st = self.states.get(mk)
                if st is None or st.info.quote != "EUR":
                    continue
                if o["cote"] == "buy":
                    montant = D(str(o["montant_eur"]))
                    chk = self._check(st, "buy", montant, True, equity, cash, self._exposure("simulation", px) + montant,
                                      "simulation")
                    stop_papier = D(str(o["projet"].stop)) if self.precontrole_papier else None
                    r = await ex.submit(OrderRequest(mk, "buy", "market", amount_quote=montant, strategy="evenementiel",
                                                     check=chk, purpose="entree", stop_papier=stop_papier), cash)
                    fills = self.db.q("SELECT amount, price, fee FROM fills WHERE intent_id=? AND mode='simulation' "
                                      "AND side='buy'", (r.intent_id,))
                    qte = sum((D(f["amount"]) for f in fills), ZERO)
                    notionnel = sum((D(f["amount"]) * D(f["price"]) for f in fills), ZERO)
                    # En papier, SimulatedExchange ne prélève que la devise de cotation (EUR ici).
                    frais = sum((D(f["fee"]) for f in fills), ZERO)
                    pos = ev.confirmer_achat_papier(o, r.status, self.clock.now_ms(), float(qte), float(notionnel), float(frais))
                    ev.achats_en_soumission.pop(mk, None)
                    if pos is not None:
                        meta = self._kv_get("position_meta_simulation", {}, "simulation")
                        meta[mk] = {"entry_ts": pos.t, "strategy": "evenementiel", "stop": str(pos.stop)}
                        self._kv_set("position_meta_simulation", meta, "simulation")
                        cash -= notionnel + frais
                elif o["cote"] == "sell":
                    # Ne jamais convertir une demande partielle en liquidation de toute la position.
                    if o.get("part") != 1.0:
                        log.warning("sortie événementielle papier partielle ou sans fraction ignorée")
                        continue
                    pos = ev.positions.get(mk)
                    if (mk not in nouvelles_sorties or pos is None or pos.id != o.get("id")
                            or pos.sortie_a_reconcilier):
                        continue
                    nouvelles_sorties.remove(mk)  # une intention max par lot et par marché
                    try:
                        await self._sortie_evenementielle_papier(ex, ev, pos, st, equity, cash, o["raison"])
                    finally:
                        ev.sorties_en_soumission.discard(mk)
        finally:
            ev.sorties_en_soumission.difference_update(nouvelles_sorties)
            for mk, projet in achats_en_soumission.items():
                if ev.achats_en_soumission.get(mk) is projet:
                    ev.achats_en_soumission.pop(mk)
        self._remplis_hors_cycle = True

    async def _sortie_evenementielle_papier(self, ex: ExecutionEngine, ev: Any, pos: Any, st: MarketState,
                                           equity: Decimal, cash: Decimal, raison: str) -> None:
        mk = pos.marche
        avant = self.held_positions("simulation").get(mk)
        if avant is None or avant.qty != D(str(pos.qte)):
            ev.constater_sortie_papier(pos, self.clock.now_ms(), raison, "quantité non rapprochée", verifier=True)
            self.sauver_evenementiel()
            return
        meta = (self._kv_get("position_meta_simulation", {}, "simulation").get(mk) or {})
        protection = self.protect["simulation"]
        stop_existant = await protection.status(mk, avant.qty)
        stop = max(D(str(meta.get("stop") or 0)), stop_existant.trigger or ZERO)
        traces: list[SubmitResult] = []
        status, _, _ = await self._protective_exit(ex, mk, st, "evenementiel", "sortie", equity, cash, ZERO,
                                                   traces_papier=traces)
        intention = traces[-1].intent_id if traces else ""
        fills = self.db.q("SELECT amount, price, fee FROM fills WHERE intent_id=? AND mode='simulation' "
                          "AND side='sell'", (intention,)) if intention else []
        vendu = sum((D(f["amount"]) for f in fills), ZERO)
        notionnel = sum((D(f["amount"]) * D(f["price"]) for f in fills), ZERO)
        frais = sum((D(f["fee"]) for f in fills), ZERO)
        apres = self.held_positions("simulation").get(mk)
        reste = apres.qty if apres is not None else ZERO
        final = status in {"filled", "canceled", "canceledMarketProtection", "rejected", "VETOED", "NOT_PLACED"}
        verifier = (avant.qty - vendu != reste or status in {"UNKNOWN", "ERREUR"}
                    or (bool(intention) and not final))
        ev.constater_sortie_papier(pos, self.clock.now_ms(), raison, status, qte=float(vendu), reste=float(reste),
                                  notionnel=float(notionnel), frais=float(frais), verifier=verifier)
        self.sauver_evenementiel()
        if final and not verifier and apres is not None and stop > 0:
            # Un fill partiel terminal ou zéro fill n'efface pas la position ni son besoin de protection.
            await protection.ensure(mk, reste, stop, st.best_bid)

    async def boucle_haute_frequence(self) -> None:  # pragma: no cover - boucle de production
        """Chaque seconde : analyse ; historique 1 min chargé progressivement (une requête REST par seconde au plus) ;
        publication pour l'application toutes les 5 s (bornée). Une erreur n'arrête jamais la boucle."""
        dernier_pub = 0
        while True:
            t0 = time.monotonic()
            try:
                await self.hf_seconde()
                feed = self.ws_feed
                manque = [m for m in (feed.markets if feed else {}) if m not in self._hf_hist]
                if manque:
                    self._hf_hist.add(manque[0])
                    rows = await self.rest.candles(manque[0], "1m", limit=300)
                    self.hf.etat(manque[0]).charger_historique(rows)
                if self.clock.now_ms() - dernier_pub >= 5000:
                    dernier_pub = self.clock.now_ms()
                    self.publier_haute_frequence()
            except Exception as e:  # noqa: BLE001
                log.warning("analyse haute fréquence : seconde ignorée", extra={"data": {"err": type(e).__name__}})
            await asyncio.sleep(max(0.05, 1.0 - (time.monotonic() - t0)))

    def publier_haute_frequence(self) -> None:
        photos = self.hf.dernieres
        lat = sorted(self.ws_feed.stats.latencies_ms) if self.ws_feed is not None else []
        resume = {m: {k: p.get(k) for k in ("prix", "spread_bps", "var_10s", "var_60s", "var_5min", "acceleration",
                                            "volatilite_1s", "pression_acheteuse_30s", "afflux_transactions",
                                            "desequilibre_carnet", "liquidite_eur_1pct", "support_1h", "resistance_1h",
                                            "tendances", "minutes_presentes_1h")} for m, p in list(photos.items())[:40]}
        self.db.kv_set("haute_frequence", {
            "ts": self.clock.now_ms(), "mesures": {**self.hf.mesures(), "transactions_recues": self.hf_recus,
                                                   "delai_echange_reception_ms_median": lat[len(lat) // 2] if lat else None,
                                                   "delai_echange_reception_ms_p95": lat[int(len(lat) * 0.95)] if lat else None},
            "marches": resume,
            "evenementiel": self.evenementiel.etat() if self.evenementiel is not None else None,
            "anticipation": self.anticipation.etat() if self.anticipation is not None else None,
            "sorties_dynamiques": self.sorties_dynamiques.etat() if self.sorties_dynamiques is not None else None,
            # PATCH 15 : arrêtés ; tant que l'archive n'est pas vérifiée, la dernière publication d'origine est conservée
            "adaptatif": self.adaptatif.etat() if self.adaptatif is not None else getattr(self, "_hf_adaptatif_conserve", None),
        }, self.clock.now_ms())
        try:  # PATCH 21 : surveillance des baleines (publication bornée, journal repris au redémarrage)
            self.db.kv_set("baleines", self.baleines.publication(self.clock.now_ms()), self.clock.now_ms())
        except Exception:  # noqa: BLE001 — affichage seulement, jamais bloquant
            log.warning("surveillance des baleines non publiée (affichage seulement)", exc_info=True)
        try:  # PATCH 14 (accueil) : historique des valeurs des portefeuilles virtuels, écrit seulement s'il a changé
            from .strategies import persistance
            self._courbes_pub = persistance.publier_courbes(self.db, self.clock.now_ms(), self.adaptatif,
                                                            getattr(self, "_courbes_pub", -1))
        except Exception:  # noqa: BLE001 — affichage seulement, jamais bloquant
            log.warning("historique des portefeuilles virtuels non publié (affichage seulement)", exc_info=True)

    # ------------------------------------------------------------ PATCH 9 : fiche détaillée des positions (affichage)
    @staticmethod
    def _noter_entree(meta: dict[str, Any], mk: str, now: int, p: Any, intent_id: str | None) -> None:
        """PATCH 15 (contre-expertise) : les métadonnées d'une position (ouverture, stratégie, stop, horizon) ne sont
        JAMAIS écrasées par un renforcement ; le renforcement est ajouté à part. L'identifiant de l'INTENTION d'achat
        (ordre accepté, pas encore exécuté) est conservé pour rattacher la thèse aux exécutions confirmées."""
        neuf = {"entry_ts": now, "strategy": p.strategy, "stop": str(p.details.get("stop", 0)), "intent_id": intent_id,
                "horizon": p.details.get("horizon"), "cle_horizon": p.details.get("cle_horizon"),
                "experimental": bool(p.details.get("experimental"))}
        if mk in meta and meta[mk].get("entry_ts"):
            meta[mk].setdefault("renforts", []).append({k: neuf[k] for k in ("entry_ts", "strategy", "stop", "intent_id")})
        else:
            meta[mk] = neuf

    def _archiver_ouverture(self, mode: str, mk: str, now: int, p: Any, intent_id: str | None = None) -> None:
        """Conserve la décision RÉELLE qui a ouvert la position (raisons, risque, statistiques, objectifs statistiques,
        stop visé, règles de sortie de la stratégie) pour la fiche et l'historique. Affichage seulement ; ne lève jamais."""
        try:
            strat = next((x for x in self.strategies if x.name == p.strategy), None)
            params = dict(getattr(strat, "p", {}) or {})
            garder = ("regime", "esperance_nette", "ecart_type", "n_signaux_independants", "cout_aller_retour",
                      "spread_bps", "t_statistique", "taille_reduite", "objectifs", "stop", "minimum_protegeable",
                      "contrainte_liante", "profil", "fraction_retenue", "these", "horizon", "seuil_t", "methode",
                      "budget_risque_arrondi", "montant_optimiseur", "prix_reference_achat", "perte_estimee_au_stop",
                      "perte_estimee_au_stop_eur", "budget_perte_eur", "rang_classement", "experimental")
            rec = {"mode": mode, "marche": mk, "ts": now, "strategie": p.strategy, "action": p.action,
                   # PATCH 19 : instantané TRAÇABLE de la décision d'achat (jamais réécrit ensuite)
                   "version_regles": VERSION_REGLES_DECISION, "instantane_ms": now,
                   "intent_id": intent_id, "statut": "intention_acceptee (exécution à confirmer par le journal)",
                   "montant_eur": str(p.amount_quote), "type_ordre": p.order_type, "raisons": list(p.reasons)[-8:],
                   "risque": p.risk, "confiance": p.confidence, "avantage_prudent": p.edge,
                   "details": {k: p.details.get(k) for k in garder if k in p.details},
                   "sortie": {"max_bougies_1h": params.get("max_bars"), "stop_atr": 2.5, "take_profit_fixe": None}}
            arch = list(self.db.kv_get("positions_ouvertures", []) or [])
            self.db.kv_set("positions_ouvertures", (arch + [json.loads(json.dumps(rec, default=str))])[-300:], now)
            if p.details.get("these"):   # PATCH 15 : thèse d'investissement conservée DURABLEMENT (comparée après clôture)
                theses = dict(self.db.kv_get(f"theses_{mode}", {}) or {})
                theses[f"{mk}|{now}"] = json.loads(json.dumps({**p.details["these"], "ts": now, "montant_eur": str(p.amount_quote),
                                                               "intent_id": intent_id,
                                                               "statut_ordre": "intention acceptée, pas encore exécutée"},
                                                              default=str))
                self.db.kv_set(f"theses_{mode}", dict(list(theses.items())[-5000:]), now)
            achats = dict(self.db.kv_get(f"derniers_achats_{mode}", {}) or {})
            # PATCH 15 : règle de renouvellement avant tout rachat. PATCH 16 : mémoire PAR STRATÉGIE (un achat d'une autre
            # stratégie sur le même marché n'efface plus la contrainte de la première)
            par = dict((achats.get(mk) or {}).get("par_strategie") or {})
            par[p.strategy] = now
            achats[mk] = {"ts": now, "strategie": p.strategy, "par_strategie": par}
            self.db.kv_set(f"derniers_achats_{mode}", achats, now)
        except Exception:  # noqa: BLE001
            log.exception("archivage de la décision d'ouverture impossible", extra={"data": {"market": mk}})

    async def publish_graphs(self) -> None:
        """Bougies des positions DÉTENUES pour la fiche, TOUTES lues chez Bitvavo (PATCH 10 : 1 h, 4 h et 1 j ne viennent
        plus de l'historique du moteur, qui ne garde que des bougies CLÔTURÉES rafraîchies toutes les 2 h — d'où un dernier
        chandelier en retard de plusieurs heures). La dernière bougie renvoyée par Bitvavo est celle EN FORMATION (données
        réelles, non clôturées) ; l'heure de chaque lecture est publiée. Ressources bornées : 1 min chaque minute ;
        5 min, 15 min et 1 h toutes les 5 min ; 4 h et 1 j toutes les 15 min (≈ 1,7 requête publique par position et par
        minute, 10 positions au plus). Affichage seulement ; ne lève jamais."""
        now = self.clock.now_ms()
        held = set(self.held_positions("simulation")) | (set(self.held_positions("real")) if self.real_exec else set())
        cache: dict[str, Any] = getattr(self, "_graph_cache", {})
        self._graph_cache = cache
        for mk in list(cache):
            if mk not in held:
                cache.pop(mk)
        old = set(self.db.kv_get("graphiques_marches", []) or [])
        for mk in sorted(held)[:10]:
            try:
                g = cache.setdefault(mk, {"ts": {}, "bougies": {}})
                for iv, every in GRAPH_REFRESH_MS:
                    if now - g["ts"].get(iv, 0) >= every:
                        rows = await self.rest.candles(mk, iv, limit=300)
                        # Bitvavo renvoie la plus RÉCENTE d'abord : tri croissant + un seul chandelier par horodatage
                        # (le dernier reçu), pour que la bougie la plus récente soit toujours à droite
                        uniques = {int(r[0]): [int(r[0]), *(float(x) for x in r[1:6])] for r in rows}
                        g["bougies"][iv] = [uniques[t] for t in sorted(uniques)][-300:]
                        g["ts"][iv] = now
                st = self.states.get(mk)
                self.db.kv_set(f"graphique_{mk}", {"ts": now, "prix": float(st.last_price) if st and st.last_price
                                                   else None, "prix_ms": now, "lu_ms": dict(g["ts"]),
                                                   "bougies": g["bougies"]}, now)
            except Exception as e:  # noqa: BLE001 — affichage seulement : jamais bloquant
                log.warning("graphique de position indisponible", extra={"data": {"market": mk, "err": type(e).__name__}})
        for mk in old - held:
            self.db.exec("DELETE FROM kv WHERE k=?", (f"graphique_{mk}",))
        self.db.kv_set("graphiques_marches", sorted(held), now)

    def publish_live_prices(self) -> None:
        """PATCH 10 : dernier cours (ticker Bitvavo déjà lu à chaque cycle, AUCUNE requête en plus) des positions
        détenues, avec son heure, pour la bougie en formation et la ligne du prix. Une seule écriture ; ne lève jamais."""
        try:
            held = self.db.kv_get("graphiques_marches", []) or []
            if not held:
                return
            now = self.clock.now_ms()
            out = {mk: {"prix": float(st.last_price), "ms": int(st.ts_received_ms or now),
                        "bid": float(st.best_bid) if st.best_bid else None}   # PATCH 30 : prix vendable (fiche)
                   for mk in held if (st := self.states.get(mk)) is not None and st.last_price}
            self.db.kv_set("prix_direct", out, now)
        except Exception:  # noqa: BLE001
            log.warning("prix en direct non publiés")

    # ------------------------------------------------------------ PATCH 8 : mise à jour demandée depuis l'iPhone
    def update_request(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Le moteur ne met RIEN à jour lui-même (aucun accès à Docker ni au système) : il vérifie la signature du
        propriétaire (mot de passe et code déjà revérifiés par l'API), puis conserve la demande dans SA base. L'agent de
        mise à jour de l'hôte la lit, revérifie la signature et l'approbation de la version, et l'exécute. Une seule
        demande à la fois ; aucune commande arbitraire : seul un identifiant de commit (40 hexadécimaux) est accepté."""
        par_cle = isinstance(payload.get("passkey"), dict)   # PATCH 14.2 : autorisation Face ID (clé d'accès)
        if par_cle:
            a = payload["passkey"].get("autorisation") if isinstance(payload["passkey"].get("autorisation"), dict) else {}
            fields: dict[str, Any] = a
        else:
            sf = payload.get("sig_fields")
            fields = sf if isinstance(sf, dict) else {}
        commit = str(fields.get("commit") or "")
        if not re.fullmatch(r"[0-9a-f]{40}", commit) or payload.get("commit") != commit:
            return {"ok": False, "reasons": ["version invalide : identifiant de commit complet (40 caractères) attendu"]}
        now = self.clock.now_ms()
        cur = self.db.kv_get("maj_demande") or {}
        if cur and now - int(cur.get("ts", 0)) < MAJ_DEMANDE_TTL_MS:   # vérifié AVANT de consommer l'autorisation
            return {"ok": False, "reasons": ["une demande de mise à jour est déjà en attente ou en cours"]}
        if par_cle:
            why, _a = self._verify_passkey(payload, {"installer", "revenir"})
            if why is not None:
                return {"ok": False, "reasons": [f"autorisation Face ID refusée : {why}"]}
            demande = {"id": str(a["nonce"])[:64], "commit": commit, "ts": now, "action": a["action"],
                       "passkey": {"autorisation": a, "assertion": payload["passkey"].get("assertion")}}
        else:
            if not payload.get("password_ok"):
                return {"ok": False, "reasons": ["ré-authentification du propriétaire requise"]}
            why = self._verify_signed("update_request", payload)
            if why is not None:
                return {"ok": False, "reasons": [f"phrase de signature : {why}"]}
            demande = {"id": str(payload["sig_nonce"])[:64], "commit": commit, "ts": now,
                       "signature": {k: payload.get(k) for k in ("signature", "sig_ts", "sig_nonce", "sig_fields")}}
        self.db.kv_set("maj_demande", demande, now)
        self.notifier.notify("securite", f"Mise à jour demandée par le propriétaire : version {commit[:12]}",
                             dedup_key=f"maj-{demande['id']}")
        return {"ok": True, "note": "demande transmise au service de mise à jour du serveur ; suivez la progression ici"}

    # ------------------------------------------------------------ profil de stratégie et capital fictif
    def profile(self) -> P.Profil | None:
        """PATCH 25 : les profils manuels sont SUPPRIMÉS. La simulation utilise la gestion automatique du risque
        (`portfolio/risque_auto.py`) ; None = aucun profil uniforme. Conservé pour la compatibilité des appels."""
        return None

    def migrer_profil(self) -> dict[str, Any] | None:
        """PATCH 25 — migration UNIQUE des données existantes : l'ancien choix de profil (kv `profil_strategie`) et son
        historique sont CONSERVÉS tels quels (lecture, audit) ; la marque `risque_migration` enregistre la bascule vers
        la gestion automatique. Aucune position, aucun stop, aucune transaction n'est modifié. Idempotent."""
        if self.db.kv_get("risque_migration"):
            return None
        now = self.clock.now_ms()
        cur = self.db.kv_get("profil_strategie") or {}
        ancien = cur.get("profil") if isinstance(cur, dict) else None
        mig = {"ts": now, "ancien_profil": ancien or P.DEFAULT, "ancien_profil_choisi": bool(ancien),
               "nouveau": "automatique", "positions_modifiees": 0,
               "note": "profils manuels supprimés (patch 25) ; les positions ouvertes gardent leurs stops et protections"}
        self.db.kv_set("risque_migration", mig, now)
        hist = self.db.kv_get("profil_historique", []) or []
        hist = (hist + [{"ts": now, "de": ancien or P.DEFAULT, "vers": "automatique", "par": "migration patch 25"}])[-50:]
        self.db.kv_set("profil_historique", hist, now)
        self.db.exec("INSERT INTO audit(ts,actor,action,ip,ok,details) VALUES(?,?,?,?,?,?)",
                     (now, "moteur", "gestion automatique du risque", "moteur", 1, json.dumps(mig, ensure_ascii=False)))
        return mig

    def set_profile(self, name: Any, actor: str = "owner") -> dict[str, Any]:
        """PATCH 25 : commande retirée (profils supprimés). Une demande ancienne est REFUSÉE et journalisée ; rien ne
        change."""
        return {"ok": False, "reasons": ["les profils de risque manuels ont été supprimés : la gestion automatique du "
                                         "risque règle chaque opportunité"]}

    def add_sim_capital(self, amount: Any, actor: str = "owner") -> dict[str, Any]:
        """Apport de capital FICTIF à la simulation : un flux externe « dépôt » identifié, comme un virement. Rien n'est
        effacé : historique, pertes et performances restent ; le rendement (TWR) et le résultat de trading excluent
        les apports. Aucun effet sur le mode réel ni sur Bitvavo."""
        try:
            amt = D(str(amount)).quantize(D("0.01"))
        except (ArithmeticError, ValueError, TypeError):
            return {"ok": False, "reasons": ["montant invalide"]}
        if not amt.is_finite() or amt < SIM_DEPOSIT_MIN_EUR or amt > SIM_DEPOSIT_MAX_EUR:
            return {"ok": False, "reasons": [f"montant hors bornes ({SIM_DEPOSIT_MIN_EUR} à {SIM_DEPOSIT_MAX_EUR} €)"]}
        tot = self.db.one("SELECT COALESCE(SUM(CAST(value_eur AS REAL)),0) t FROM external_flows WHERE mode='simulation' "
                          "AND kind='deposit' AND source='apport_fictif'")
        if D(str(tot["t"] if tot else 0)) + amt > SIM_DEPOSITS_TOTAL_MAX_EUR:
            return {"ok": False, "reasons": [f"cumul des apports fictifs plafonné à {SIM_DEPOSITS_TOTAL_MAX_EUR} €"]}
        now = self.clock.now_ms()
        fid = f"sim-apport-{new_id()}"
        self.db.exec("INSERT INTO external_flows(id,ts,mode,kind,symbol,amount,value_eur,source,identified,note)"
                     " VALUES(?,?,?,?,?,?,?,?,1,?)", (fid, now, "simulation", "deposit", "EUR", fmt(amt), fmt(amt),
                                                      "apport_fictif", f"capital fictif ajouté depuis l'application ({actor})"))
        if self.paper is not None:
            self.paper.external_deposit("EUR", amt)  # le simulateur voit les mêmes euros que la comptabilité
        self.db.exec("INSERT INTO audit(ts,actor,action,ip,ok,details) VALUES(?,?,?,?,?,?)",
                     (now, actor, "apport de capital fictif", "moteur", 1,
                      json.dumps({"montant_eur": fmt(amt), "flux": fid}, ensure_ascii=False)))
        self.snapshot(force=True)  # sous-période du rendement (TWR) coupée au moment de l'apport
        return {"ok": True, "montant_eur": fmt(amt), "flux": fid,
                "note": "capital FICTIF ajouté ; historique, pertes et performances conservés"}

    def _sim_flows(self) -> list[tuple[int, float]]:
        """Apports (+) et retraits (−) identifiés de la simulation, en EUR, pour le bilan (rendement hors apports)."""
        return [(int(r["ts"]), float(D(r["value_eur"])) * (1 if r["kind"] == "deposit" else -1))
                for r in self.db.q("SELECT ts, kind, value_eur FROM external_flows WHERE mode='simulation' AND "
                                   "identified=1 ORDER BY ts")]

    # ------------------------------------------------------------ PATCH 25 : mode expérimental de la simulation
    def experimental_actif(self) -> bool:
        from .portfolio import experimental as EX

        return bool((self.db.kv_get(EX.CLE_REGLAGE) or {}).get("actif"))

    def autorisation_experimentale(self) -> str | None:
        """PATCH 27 : « proprietaire » si le propriétaire a autorisé les stratégies expérimentales (simulation)."""
        from .portfolio import experimental as EX

        r = self.db.kv_get(EX.CLE_REGLAGE) or {}
        return r.get("autorisation") if r.get("actif") else None

    def set_experimental(self, actif: Any, actor: str = "owner", autorisation: Any = None) -> dict[str, Any]:
        """Active ou désactive le mode expérimental (SIMULATION seulement ; commande signée du propriétaire). Ne touche ni
        au mode réel, ni aux positions ouvertes, ni aux protections ; désactivé, plus aucune position expérimentale."""
        from .portfolio import experimental as EX

        if not isinstance(actif, bool):
            return {"ok": False, "reasons": ["valeur invalide (vrai ou faux attendu)"]}
        if autorisation not in (None, "laboratoire", "proprietaire"):
            return {"ok": False, "reasons": ["autorisation invalide"]}
        now = self.clock.now_ms()
        old = self.experimental_actif()
        reglage = {"actif": actif, "depuis_ms": now, "par": actor,
                   "autorisation": (autorisation or "laboratoire") if actif else None,
                   "portee": "simulation uniquement ; exposition expérimentale ≤ 10 % ; trading réel inchangé (désactivé)"}
        self.db.kv_set(EX.CLE_REGLAGE, reglage, now)
        self.db.exec("INSERT INTO audit(ts,actor,action,ip,ok,details) VALUES(?,?,?,?,?,?)",
                     (now, actor, "mode expérimental", "moteur", 1,
                      json.dumps({"de": old, "vers": actif, "autorisation": reglage["autorisation"],
                                  "portee": "simulation, nouvelles entrées"}, ensure_ascii=False)))
        self.last_decision_ms = 0
        return {"ok": True, "actif": actif}

    def exploration_active(self) -> bool:
        from .portfolio import exploration as XP

        return bool((self.db.kv_get(XP.CLE_REGLAGE) or {}).get("actif"))

    def set_exploration(self, actif: Any, actor: str = "owner") -> dict[str, Any]:
        """PATCH 29 — active ou arrête l'exploration contrôlée (SIMULATION seulement ; commande du propriétaire, avec
        confirmation côté API). Ne touche ni au réel, ni aux positions ouvertes, ni aux protections."""
        from .portfolio import exploration as XP

        if not isinstance(actif, bool):
            return {"ok": False, "reasons": ["valeur invalide (vrai ou faux attendu)"]}
        if actif and self.exec is not None and self.exec.mode != "simulation":
            return {"ok": False, "reasons": ["exploration réservée à la simulation"]}
        now = self.clock.now_ms()
        old = self.exploration_active()
        self.db.kv_set(XP.CLE_REGLAGE, {"actif": actif, "depuis_ms": now, "par": actor,
                                        "portee": "simulation uniquement ; 5 à 10 € par position ; 50 € et 3 positions "
                                                  "au plus ; trading réel inchangé (désactivé)"}, now)
        self.db.exec("INSERT INTO audit(ts,actor,action,ip,ok,details) VALUES(?,?,?,?,?,?)",
                     (now, actor, "exploration contrôlée", "moteur", 1,
                      json.dumps({"de": old, "vers": actif, "portee": "simulation, nouvelles entrées"},
                                 ensure_ascii=False)))
        self.last_decision_ms = 0
        return {"ok": True, "actif": actif}

    def _contexte_exploration(self, mode: str, held: dict[str, Any], meta: dict[str, Any]) -> Any:
        """Contexte de l'exploration contrôlée pour ce cycle (None : désactivée, réel, ou en échec). Le budget et le
        nombre de positions comptent TOUTES les positions expérimentales ouvertes (PATCH 25, 27 et 29)."""
        from .portfolio import exploration as XP

        if mode != "simulation" or not self.exploration_active():
            return None
        try:
            exp = [mk for mk in held if (meta.get(mk) or {}).get("experimental")]
            engage = sum((held[mk].qty * held[mk].avg_cost for mk in exp), ZERO)
            return XP.ContexteExploration(engage=engage, positions=len(exp))
        except Exception:  # noqa: BLE001 — en cas d'échec, aucune exploration (jamais l'inverse)
            log.exception("exploration contrôlée indisponible ce cycle")
            return None

    def _journaliser_exploration(self, mk: str, now: int, p: Any, intent_id: str | None) -> None:
        from .portfolio import exploration as XP

        e = p.details.get("experimental") or {}
        j = list(self.db.kv_get(XP.CLE_JOURNAL, []) or [])
        j.append({"ts": now, "marche": mk, "strategie": p.strategy, "montant_eur": str(p.amount_quote),
                  "intent_id": intent_id, "stop": p.details.get("stop"), "t": e.get("t"), "seuil_t": e.get("seuil_t"),
                  "n_cycles": e.get("n_cycles"), "esperance_nette": e.get("esperance_nette"),
                  "prix_reference_achat": p.details.get("prix_reference_achat"),
                  "perte_au_stop_eur": p.details.get("perte_estimee_au_stop_eur")})
        self.db.kv_set(XP.CLE_JOURNAL, j[-2000:], now)

    def _contexte_experimental(self, mode: str, held: dict[str, Any], meta: dict[str, Any], now: int,
                               reactif: bool) -> Any:
        """Contexte du mode expérimental pour ce cycle (None : désactivé, réel, ou en échec)."""
        from .portfolio import experimental as EX

        if mode != "simulation" or not self.experimental_actif():
            return None
        try:
            if not reactif:      # mutualisation tenue à jour par petits lots (5 marchés par cycle)
                self.mutualisation.maj(self.decider.strategies, self.candles, list(self.states), now)
            exp = [mk for mk in held if (meta.get(mk) or {}).get("experimental")]
            engage = sum((held[mk].qty * held[mk].avg_cost for mk in exp), ZERO)
            return EX.ContexteExperimental(loi_pour=self.mutualisation.loi, engage=engage, positions=len(exp))
        except Exception:  # noqa: BLE001 — en cas d'échec, aucune position expérimentale (jamais l'inverse)
            log.exception("mode expérimental indisponible ce cycle")
            return None

    def _journaliser_experimental(self, mk: str, now: int, p: Any, intent_id: str | None) -> None:
        from .portfolio import experimental as EX

        e = p.details.get("experimental") or {}
        if p.details.get("methode") == "stratégie expérimentale (PATCH 27)":
            from .portfolio import strategies_experimentales as SE

            j = list(self.db.kv_get(SE.CLE_JOURNAL, []) or [])
            j.append({"ts": now, "marche": mk, "strategie": p.strategy, "montant_eur": str(p.amount_quote),
                      "intent_id": intent_id, "stop": p.details.get("stop"), "signal": e.get("signal"),
                      "budget_risque": e.get("budget_risque"), "perte_au_stop_eur": p.details.get("perte_estimee_au_stop_eur"),
                      "structure": e.get("structure")})
            self.db.kv_set(SE.CLE_JOURNAL, j[-2000:], now)
            return
        j = list(self.db.kv_get(EX.CLE_JOURNAL, []) or [])
        j.append({"ts": now, "marche": mk, "strategie": p.strategy, "montant_eur": str(p.amount_quote),
                  "intent_id": intent_id, "stop": p.details.get("stop"),
                  "proba_positive": e.get("proba_positive"), "esperance_posteriori": e.get("esperance_posteriori"),
                  "n_cycles_marche": e.get("n_cycles_marche"),
                  "refus_moteur_principal": (e.get("refus_moteur_principal") or [])[:3]})
        self.db.kv_set(EX.CLE_JOURNAL, j[-2000:], now)

    async def _suivre_sorties_exp(self, now: int, held: dict[str, Any], meta: dict[str, Any]) -> dict[str, str]:
        """PATCH 27 : positions des stratégies expérimentales ouvertes ; une position disparue (stop, sortie, vente)
        date la dernière sortie de sa stratégie (carence du laboratoire). Les bougies 15 min restent relues tant
        qu'une position est ouverte, même si le mode est désactivé ensuite (règle de sortie toujours appliquée)."""
        from .portfolio import strategies_experimentales as SE

        ouvertes = {mk: str((meta.get(mk) or {}).get("strategy")) for mk in held
                    if (meta.get(mk) or {}).get("strategy") in SE.PRIORITAIRES}
        etat = dict(self.db.kv_get(SE.CLE_SORTIES, {}) or {})
        avant = dict(etat.get("ouvertes") or {})
        sorties = dict(etat.get("sorties") or {})
        for mk, nom in avant.items():
            if mk not in ouvertes:
                sorties[nom] = now
        if ouvertes != avant or sorties != etat.get("sorties"):
            self.db.kv_set(SE.CLE_SORTIES, {"ouvertes": ouvertes, "sorties": sorties}, now)
        if ouvertes:
            try:
                await self.flux_exp.maj(self.rest, now)
            except Exception:  # noqa: BLE001 — sans données, aucune sortie de stratégie : le stop natif reste posé
                log.warning("bougies 15 min expérimentales non relues")
        flux = self.flux_exp
        self.decider.sortie_experimentale = (
            lambda m, pos: SE.sortie(flux, self.clock.now_ms(), pos.strategy, m, int(pos.entry_ts)))
        return ouvertes

    async def _candidats_strategies_exp(self, mode: str, now: int, held: dict[str, Any], meta: dict[str, Any],
                                        equity: Decimal, cash: Decimal, exp_ctx: Any, candidats: list[dict[str, Any]],
                                        entrees: list[dict[str, Any]]) -> None:
        """PATCH 27 — propositions d'achat EXPÉRIMENTALES (autorisation du propriétaire, simulation). Elles suivent
        ensuite le chemin ordinaire : classement après les opportunités validées, invariants, Guardian, stop natif."""
        from .portfolio import strategies_experimentales as SE
        from .portfolio.decision import Proposal, perte_au_stop
        from .portfolio.sizing import min_achat_protegeable

        ouvertes = await self._suivre_sorties_exp(now, held, meta)
        if mode != "simulation" or self.autorisation_experimentale() != "proprietaire":
            return
        try:
            await self.flux_exp.maj(self.rest, now)
            sorties = dict((self.db.kv_get(SE.CLE_SORTIES, {}) or {}).get("sorties") or {})
            sigs = SE.signaux(self.flux_exp, now, sorties, ouvertes)
        except Exception:  # noqa: BLE001 — en cas d'échec : aucun achat expérimental (jamais l'inverse)
            log.exception("stratégies expérimentales indisponibles ce cycle")
            return
        for g in sigs:
            if "refus" in g:
                entrees.append({"market": "-", "strategy": "expérimental", "action": "attendre", "accepted": False,
                                "reasons": [g["refus"]]})
                continue
            mk, nom = g["marche"], g["strategie"]
            st = self.states.get(mk)
            p = Proposal(mk, "attendre", nom, reasons=[f"{nom} (EXPÉRIMENTAL, non validé) : S = {g['S']:.2f}, "
                                                      f"accord {g['A']} horizons"])
            ent = {"market": mk, "strategy": nom, "action": "attendre", "accepted": False, "reasons": p.reasons,
                   "experimental": True, "decision_ms": now, "bougie_ms": g["barre_ms"],
                   "prix_achat": float(st.best_ask or 0) or None if st else None,
                   "prix_vente": float(st.best_bid or 0) or None if st else None}
            entrees.append(ent)
            if st is None or st.info is None:
                p.reasons.append("marché non suivi par le moteur : aucun achat")
                continue
            el = check_eligibility(st, self.limits, now, self.s.quote_currency, self.clock_skew_ms)
            if not el.eligible:
                p.reasons.append("marché non éligible : " + "; ".join(el.reasons)[:200])
                continue
            if mk in held:
                p.reasons.append("position déjà ouverte sur ce marché (aucun renforcement)")
                continue
            bid, ask = st.best_bid, st.best_ask
            if not bid or not ask or bid <= 0:
                p.reasons.append("carnet indisponible : aucun achat")
                continue
            ecart = float((ask - bid) / ask)
            if ecart > SE.REGLES.ecart_max:
                p.reasons.append(f"écart achat/vente {ecart:.2%} > {SE.REGLES.ecart_max:.2%}")
                continue
            stop = D(str(float(bid) * (1 - g["stop_frac"])))
            g_cout = ecart / 2 + 0.001
            perte = perte_au_stop(float(ask), float(stop), g_cout, float(self.fee_taker))
            min_prot = min_achat_protegeable(st.info, ask, stop, glissement=D(str(ecart)) + D("0.005"))
            if min_prot is None:
                p.reasons.append("position minimale impossible à protéger par un stop")
                continue
            minimum = max(st.info.min_order_quote * (1 + self.fee_taker), min_prot)
            exp_mk = [x for x in held if (meta.get(x) or {}).get("experimental")]
            correle = SE.correlation_max(self.flux_exp, mk, exp_mk) > SE.REGLES.correlation_max
            montant, motif, risque = SE.montant(equity, exp_ctx.engage, exp_ctx.positions, perte, minimum,
                                                st.quote_volume_24h, correle)
            if motif:
                p.reasons.append(motif)
                continue
            if montant > cash:
                p.reasons.append("trésorerie fictive insuffisante")
                continue
            structure = None
            try:
                from .analyse.structure import reconnaitre
                if mk in self.candles:
                    structure = reconnaitre(self.candles[mk])
            except Exception:  # noqa: BLE001 — information seulement
                structure = None
            p.action, p.amount_quote, p.order_type = "acheter", montant, "market"
            p.reasons.append(f"achat EXPÉRIMENTAL autorisé par le propriétaire : {montant:.2f} € (risque "
                             f"{risque:.2%} du capital au stop{', réduit : position corrélée ouverte' if correle else ''})")
            p.details.update({
                "methode": SE.METHODE, "stop": float(stop), "prix_reference_achat": float(ask),
                "minimum_protegeable": float(min_prot), "perte_estimee_au_stop": round(perte, 6),
                "perte_estimee_au_stop_eur": round(float(montant) * perte, 4),
                "budget_perte_eur": round(float(equity) * SE.REGLES.risque_max, 4),
                "experimental": {"autorisation": "proprietaire", "strategie": nom, "signal": g,
                                 "budget_risque": risque, "correle": correle, "structure": structure,
                                 "reference_laboratoire_eur": SE.REFERENCES_LABO.get(nom),
                                 "statut": "EXPÉRIMENTAL : déficitaire au laboratoire, non validé"},
                "these": {"marche": mk, "strategie": nom, "horizon": f"≤ {g['detention_max_h']:.0f} h",
                          "invalidation_prix": float(stop),
                          "conditions_sortie": [f"stop de protection −3·σ·√16 ({g['stop_frac']:.2%})",
                                                "potentiel épuisé (S < 0 ou accord < 2)",
                                                f"durée maximale {g['detention_max_h']:.0f} h"],
                          "statut": "EXPÉRIMENTAL : rentabilité non démontrée (laboratoire déficitaire)"}})
            ent.update(action="acheter", reasons=list(p.reasons))
            candidats.append({"market": mk, "st": st, "p": p, "ent": ent, "cash_eval": cash,
                              "args": (st.info, st, self.candles.get(mk), ZERO, {}, None)})

    def set_filters(self, names: Any, actor: str = "owner") -> dict[str, Any]:
        """Active (ou retire) des filtres des piliers pour les NOUVELLES entrées de la simulation. L'API ne transmet que
        des filtres VALIDÉS par le laboratoire ; un filtre ne peut que refuser des entrées, jamais en ajouter ni toucher
        une sortie, un stop ou le mode réel."""
        from .analyse.filtres import FILTRES

        if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
            return {"ok": False, "reasons": ["liste de filtres invalide"]}
        bad = [n for n in names if n not in FILTRES]
        if bad:
            return {"ok": False, "reasons": [f"filtre inconnu : {', '.join(bad)[:100]}"]}
        now = self.clock.now_ms()
        old = sorted(self.db.kv_get("filtres_actifs_simulation", []) or [])
        new = sorted(set(names))
        self.db.kv_set("filtres_actifs_simulation", new, now)
        self.db.exec("INSERT INTO audit(ts,actor,action,ip,ok,details) VALUES(?,?,?,?,?,?)",
                     (now, actor, "filtres des piliers", "moteur", 1,
                      json.dumps({"de": old, "vers": new, "portee": "simulation, nouvelles entrées"}, ensure_ascii=False)))
        self.last_decision_ms = 0
        return {"ok": True, "filtres": new}

    def ack_flow(self, flow_id: str, note: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        r = self.db.one("SELECT * FROM external_flows WHERE id=?", (flow_id,))
        if r is None:
            return {"ok": False, "reasons": ["flux inconnu"]}
        if r["mode"] == "real" and self.command_key is None:
            return {"ok": False, "reasons": ["rapprochement d'un flux réel : clé de vérification des commandes absente"]}
        if r["mode"] == "real":
            # rapprocher un flux RÉEL modifie la comptabilité du compte : signature du propriétaire exigée
            why = self._verify_signed("ack_flow", payload or {})
            signed = (payload or {}).get("sig_fields") or {}
            if why is None and signed.get("flow_id") != flow_id:
                why = "champs signés incohérents (flow_id)"
            if why is not None:
                return {"ok": False, "needs_signature": "ack_flow", "reasons": [f"rapprochement d'un flux réel : {why}"]}
        px = self.prices_eur()
        amt = D(r["amount"])
        val = amt if r["symbol"] == "EUR" else amt * px.get(r["symbol"], ZERO)
        if r["symbol"] != "EUR" and val <= 0:
            return {"ok": False, "reasons": ["valorisation EUR indisponible : réessayer quand le prix est connu"]}
        self.db.exec("UPDATE external_flows SET identified=1, value_eur=?, note=? WHERE id=?", (fmt(val), note, flow_id))
        return {"ok": True}

    async def preflight(self, for_real: bool) -> dict[str, bool]:
        now = self.clock.now_ms()
        fresh = [st for st in self.states.values() if data_age_ms(st, now, self.clock_skew_ms) <= self.limits.max_stale_ms]
        pf = {
            "donnees_marche_fraiches": bool(fresh),
            "aucun_ordre_inconnu": self.db.one("SELECT 1 FROM intents WHERE status IN ('UNKNOWN','SUBMITTING')") is None,
            "aucun_flux_non_identifie": self.db.one("SELECT 1 FROM external_flows WHERE identified=0") is None,
            "integrite_etat": self.guardian.verify_integrity() if self.guardian.integrity_enabled else not for_real,
        }
        if for_real:
            # phase 5 : le réel exige que la base du moteur, le canal de commandes et l'affichage soient distincts
            pf["bases_separees"] = self.bases_separated()
            pf["horloge_synchronisee"] = self.clock_skew_known and abs(self.clock_skew_ms) <= CLOCK_SKEW_ALERT_MS
            pf["point_acces_bitvavo_officiel"] = self.official_endpoints()
            pf["aucun_ordre_ouvert_inconnu"] = not (self.db.kv_get("ordres_ouverts_rapprochement") or {}).get("inconnus")
            pf["cles_api_presentes"] = self.real_exchange is not None and getattr(self.real_exchange, "has_credentials", False)
            from .core.attest import verify_proof
            from .core.config import ROOT

            why_t = verify_proof(self.db.kv_get("acceptance_proof"), self.guardian._key, ROOT, now)
            self.db.kv_set("acceptance_proof_check", {"ts": now, "raisons": why_t}, now)
            pf["tests_acceptation_ok"] = not why_t
            pf["reconciliation_ok"] = await self._reconcile_real() if self.real_exchange else False
        return pf

    def official_endpoints(self) -> bool:
        """Réel : uniquement contre l'API OFFICIELLE de Bitvavo (D9) — une URL détournée par l'environnement
        enverrait les requêtes signées ailleurs."""
        return (self.s.bitvavo_rest_url.rstrip("/") == OFFICIAL_REST_URL
                and self.s.bitvavo_ws_url.startswith(OFFICIAL_WS_PREFIX))

    async def measure_clock_skew(self) -> None:
        """Décalage heure de l'échange − heure locale, mesuré sur /v2/time PUBLIC (D2). Au-delà de 5 s : alerte ;
        le réel est refusé (pré-requis `horloge_synchronisee`). Utilisé dans le calcul de l'âge des données."""
        timer = getattr(self.rest, "time", None)
        if timer is None:
            return
        t0 = self.clock.now_ms()
        try:
            server = int(await timer())
        except Exception as e:  # noqa: BLE001 — mesure impossible : jamais bloquant pour la boucle
            log.warning("mesure du décalage d'horloge impossible", extra={"data": {"err": repr(e)[:200]}})
            return
        t1 = self.clock.now_ms()
        self.clock_skew_ms = server - (t0 + t1) // 2
        self.clock_skew_known = True
        if self.ws_feed is not None:
            self.ws_feed.clock_skew_ms = self.clock_skew_ms
        self.last_clock_sync_ms = t1
        self.db.kv_set("decalage_horloge", {"ms": self.clock_skew_ms, "ts": t1,
                                            "alerte": abs(self.clock_skew_ms) > CLOCK_SKEW_ALERT_MS}, t1)
        if abs(self.clock_skew_ms) > CLOCK_SKEW_ALERT_MS:
            self.notifier.notify("incident", f"Horloge du serveur décalée de {self.clock_skew_ms / 1000:.1f} s par "
                                 "rapport à Bitvavo : vérifier NTP (réel refusé)", dedup_key="decalage_horloge")

    async def check_open_orders(self, ex: ExecutionEngine) -> dict[str, Any]:
        """Rapproche les ordres OUVERTS chez l'échange (/ordersOpen) et le journal (D7) : un ordre inconnu du
        journal (créé hors du moteur, ou journal restauré trop ancien) est compté, signalé et bloque le réel."""
        now = self.clock.now_ms()
        orders = await ex.ex.open_orders()
        known = {r["exchange_order_id"] for r in self.db.q(
            "SELECT exchange_order_id FROM intents WHERE mode=? AND exchange_order_id IS NOT NULL", (ex.mode,))}
        unknown = [str(o.get("orderId")) for o in orders if str(o.get("orderId")) not in known]
        row = self.db.one("SELECT COUNT(*) n FROM intents WHERE mode=? AND status IN "
                          "('new','partiallyFilled','awaitingTrigger')", (ex.mode,))
        active = row["n"] if row else 0
        rep = {"ts": now, "mode": ex.mode, "ouverts_echange": len(orders), "actifs_journal": int(active),
               "inconnus": unknown[:50]}
        self.db.kv_set("ordres_ouverts_rapprochement", rep, now)
        if unknown:
            self.notifier.notify("ordre_inconnu", f"{len(unknown)} ordre(s) ouvert(s) chez Bitvavo inconnu(s) du "
                                 "journal : vérifier avant toute reprise du réel", dedup_key="ordres-ouverts-inconnus")
            if ex.mode == "real":
                self.guardian.pause("engine", "ordres ouverts inconnus du journal chez l'échange")
        return rep

    def purge_history(self) -> dict[str, int]:
        """Purge BORNÉE de engine.db (D8) : décisions, intentions VETOED, instantanés d'equity (au-delà de la
        rétention : un par jour conservé, pour les exports), bougies. Jamais les fills, flux, ordres actifs."""
        now = self.clock.now_ms()
        days = self.s.retention_days
        cut = {k: now - int(v) * 86_400_000 for k, v in days.items()}
        out: dict[str, int] = {}
        with self.db.tx() as c:
            out["decisions"] = c.execute(
                "DELETE FROM decisions WHERE rowid IN (SELECT rowid FROM decisions WHERE ts < ? LIMIT ?)",
                (cut["decisions"], PURGE_BATCH)).rowcount
            out["intents_vetoed"] = c.execute(
                "DELETE FROM intents WHERE rowid IN (SELECT rowid FROM intents WHERE status='VETOED' AND ts < ? LIMIT ?)",
                (cut["intents_vetoed"], PURGE_BATCH)).rowcount
            out["equity"] = c.execute(
                "DELETE FROM equity_snapshots WHERE rowid IN (SELECT rowid FROM equity_snapshots WHERE ts < ? AND "
                "ts NOT IN (SELECT MAX(ts) FROM equity_snapshots WHERE ts < ? GROUP BY mode, ts / 86400000) LIMIT ?)",
                (cut["equity"], cut["equity"], PURGE_BATCH)).rowcount
            out["candles"] = c.execute(
                "DELETE FROM candles WHERE rowid IN (SELECT rowid FROM candles WHERE ts < ? LIMIT ?)",
                (cut["candles"], PURGE_BATCH)).rowcount
        self.last_purge_ms = now
        self.db.kv_set("purge_historique", {"ts": now, "lignes": out, "retention_jours": days}, now)
        return out

    def bases_separated(self) -> bool:
        """Trois fichiers distincts et canal de commandes NON inscriptible par le
        moteur (montage :ro) ; un lien symbolique est refusé (contre-expertise sécurité phase 5, failles 5 et 7)."""
        if self.db.path == ":memory:":
            return False
        files = [Path(self.db.path), self.inbox.path, self.display.path]
        if any(f.is_symlink() for f in files):
            return False
        paths = {f.resolve() for f in files}
        return len(paths) == 3 and not channel_writable(self.inbox.path)

    # ------------------------------------------------------------ capital authentifié (phase 5)
    async def authenticated_capital(self) -> AuthCapital:
        """Soldes lus CHEZ BITVAVO par le moteur (requête signée avec ses clés), recoupés avec son journal.
        Jamais lu dans une base : ni la base d'affichage, ni le canal de commandes n'entrent dans ce calcul."""
        now = self.clock.now_ms()
        ex = self.real_exchange
        res: AuthCapital
        if ex is None:
            res = unavailable(now, "aucun compte réel attaché")
        else:
            cache = self._auth_cache
            if cache is None or now - cache[0] > AUTH_REFRESH_MS:
                try:
                    bal = await ex.balance()
                    if not isinstance(bal, list):
                        raise ValueError("réponse de solde inattendue")
                    cache = (self.clock.now_ms(), bal)
                    self._auth_cache = cache
                except Exception as e:  # noqa: BLE001 - erreur réseau, API, format : jamais d'achat sur l'inconnu
                    self._auth_cache = None
                    cache = None
                    log.error("soldes Bitvavo illisibles", extra={"data": {"err": repr(e)}})
                    res = unavailable(now, f"{type(e).__name__}")
            if cache is not None:
                led = self._ledger("real")
                excluded = set(self._kv_get("real_excluded_symbols", [], "real"))
                res = authenticate_capital(cache[1], cache[0], self.clock.now_ms(), dict(led.s.cash),
                                           {s: p.qty for s, p in led.s.positions.items()}, excluded,
                                           self.prices_eur(), self.limits)
        self._auth = res
        self.db.kv_set("capital_authentifie", res.as_display(), now)  # copie d'affichage
        if not res.ok:
            self.notifier.notify("securite", "Achats réels suspendus : " + "; ".join(res.reasons),
                                 dedup_key=f"auth-{res.reasons[0][:48]}")
        return res

    @staticmethod
    def _apply_auth(chk: IntentCheck, auth: AuthCapital | None) -> IntentCheck:
        if auth is not None and auth.ok:
            chk.authenticated_equity, chk.authenticated_cash, chk.authenticated_ts = (auth.equity_eur,
                                                                                      auth.eur_available, auth.ts)
        else:
            chk.authenticated_equity = chk.authenticated_cash = chk.authenticated_ts = None
            chk.authenticated_reasons = list(auth.reasons) if auth is not None else ["soldes non vérifiés"]
        return chk

    async def _reconcile_real(self) -> bool:
        """Compare le journal réel aux soldes Bitvavo ; enregistre les flux identifiés, signale les autres.
        Premier rapprochement : les soldes existants sont enregistrés comme solde d'ouverture (EUR) ; les
        autres actifs déjà détenus sont EXCLUS du périmètre du robot (jamais vendus par lui)."""
        ex = self.real_exchange
        if ex is None:
            return False
        try:
            bal = await ex.balance()
            self._auth_cache = (self.clock.now_ms(), list(bal))  # soldes frais : réutilisés pour le capital authentifié
            since = int(self.db.kv_get("recon_since_ms", 0))
            start = max(0, since - RECON_OVERLAP_MS) if since else None
            deps = await ex.deposit_history(start)
            wds = await ex.withdrawal_history(start)
        except (BitvavoError, Exception) as e:  # noqa: BLE001
            log.error("réconciliation impossible", extra={"data": {"err": repr(e)}})
            return False
        now = self.clock.now_ms()

        def key(prefix: str, d: dict[str, Any]) -> str:
            return f"{prefix}-{d.get('txId') or d.get('timestamp')}-{d.get('symbol')}-{d.get('amount')}"

        if (not self._kv_get("real_opening_done", False, "real") and self.store is not None
                and self.db.one("SELECT 1 FROM fills WHERE mode='real' LIMIT 1") is not None):
            # le magasin d'état a été perdu/réinitialisé : refaire l'ouverture exclurait les positions du robot
            self.guardian.incident("magasin d'état du moteur perdu alors que des transactions réelles existent : "
                                   "restaurer /state depuis la sauvegarde")
            if self.store is not None:
                self.store.set("falsification", "magasin perdu avec historique réel")
            return False
        if not self._kv_get("real_opening_done", False, "real"):
            # Les mouvements antérieurs sont déjà dans le solde d'ouverture : on les marque comme intégrés.
            with self.db.tx() as c:
                for prefix, lst in (("dep", deps), ("wd", wds)):
                    for d in lst:
                        c.execute("INSERT OR IGNORE INTO external_flows(id,ts,mode,kind,symbol,amount,value_eur,source,"
                                  "identified,note) VALUES(?,?,?,?,?,?,?,?,1,?)",
                                  (key(prefix, d), int(d.get("timestamp", now)), "preopening",
                                   "deposit" if prefix == "dep" else "withdrawal", d.get("symbol"), str(d.get("amount")),
                                   "0", "bitvavo_history", "antérieur à l'ouverture : inclus dans le solde d'ouverture"))
            self._record_opening(bal, now)
            self.db.kv_set("recon_since_ms", now, now)
            self.last_recon_ms = now
            return True
        excluded = set(self._kv_get("real_excluded_symbols", [], "real"))
        led = self._ledger("real")
        expected = {k: v for k, v in led.s.cash.items() if k not in excluded}
        expected.update({s: p.qty for s, p in led.s.positions.items() if s not in excluded})
        bal = [b for b in bal if b["symbol"] not in excluded]
        known = {r["id"] for r in self.db.q("SELECT id FROM external_flows WHERE mode IN ('real','preopening')")}

        new_deps = [d for d in deps if key("dep", d) not in known and d.get("symbol") not in excluded]
        new_wds = [w for w in wds if key("wd", w) not in known and w.get("symbol") not in excluded]
        res = reconcile(expected, bal, new_deps, new_wds)
        px = self.prices_eur()
        with self.db.tx() as c:
            for fl in res.identified_flows:
                is_dep = fl["kind"] == "deposit"
                # un retrait sort du compte montant + frais de retrait
                amt = D(fl["amount"]) + (ZERO if is_dep else D(fl.get("fee", 0)))
                val = amt if fl["symbol"] == "EUR" else amt * px.get(fl["symbol"], ZERO)
                c.execute("INSERT OR IGNORE INTO external_flows(id,ts,mode,kind,symbol,amount,value_eur,source,identified)"
                          " VALUES(?,?,?,?,?,?,?,?,1)", (key("dep" if is_dep else "wd", fl), int(fl.get("timestamp", now)),
                                                         "real", fl["kind"], fl["symbol"], fmt(amt), fmt(val),
                                                         "bitvavo_history"))
            # un seul écart ouvert par actif (mis à jour), jamais une ligne par cycle
            c.execute("DELETE FROM external_flows WHERE mode='real' AND identified=0")
            for sym, amt in res.unidentified.items():
                c.execute("INSERT INTO external_flows(id,ts,mode,kind,symbol,amount,value_eur,source,identified,note)"
                          " VALUES(?,?,?,?,?,?,?,?,0,?)", (f"unk-{sym}", now, "real", "deposit" if amt > 0 else "withdrawal",
                                                           sym, fmt(abs(amt)), "0", "ecart_solde", "mouvement non identifié"))
        self.db.kv_set("recon_since_ms", now, now)
        self.last_recon_ms = now
        if not res.ok:
            self.guardian.pause("reconciliation", "mouvement manuel non identifié : rapprochement requis")
            self.notifier.notify("flux_non_identifie", f"Écart de solde non identifié : {res.unidentified}")
        return res.ok

    def _record_opening(self, bal: list[dict[str, Any]], now: int) -> None:
        excluded = []
        with self.db.tx() as c:
            for b in bal:
                total = D(b.get("available", 0)) + D(b.get("inOrder", 0))
                if total <= 0:
                    continue
                if b["symbol"] == "EUR":
                    c.execute("INSERT OR IGNORE INTO external_flows(id,ts,mode,kind,symbol,amount,value_eur,source,identified,note)"
                              " VALUES(?,?,?,?,?,?,?,?,1,?)", ("opening-EUR", now, "real", "deposit", "EUR", fmt(total),
                                                               fmt(total), "solde_ouverture", "capital affecté au robot"))
                else:
                    excluded.append(b["symbol"])
        self._kv_set("real_excluded_symbols", excluded, "real")
        self._kv_set("real_opening_done", True, "real")

    # ------------------------------------------------------------ décisions
    def _record_decision(self, mode: str, p: Any, accepted: bool, reasons: list[str], hypothetical: bool,
                         intent_id: str | None = None) -> None:
        """PATCH 16 — `intent_id` relie la décision à l'intention (puis à l'ordre et aux exécutions, qui portent déjà
        `intent_id` et `exchange_order_id`) : chaîne décision → intention → ordre → exécution vérifiable de bout en bout."""
        if intent_id:
            p.details["intent_id"] = intent_id
        self.db.exec("INSERT INTO decisions(id,ts,mode,market,strategy,action,accepted,reasons,details,hypothetical)"
                     " VALUES(?,?,?,?,?,?,?,?,?,?)",
                     (new_id(), self.clock.now_ms(), mode, p.market, p.strategy, p.action, int(accepted),
                      json.dumps(reasons, ensure_ascii=False), json.dumps({"risk": p.risk, "confidence": p.confidence,
                                                                           "edge": p.edge, **p.details}, default=str),
                      int(hypothetical)))

    async def manage_positions(self, ex: ExecutionEngine) -> None:
        """Protections natives + sorties pour les positions du mode de `ex` (permis même en pause).

        INVARIANT (phase 6) : à la sortie, toute position détenue a un stop confirmé par l'échange, ou figure dans
        `protections_<mode>` avec `protege: False` ET une notification `arret_protection` est émise. Une exception
        sur un marché (réseau, réponse inattendue) le marque non protégé ; les autres marchés sont traités.
        PATCH 18 (P0) : la première exception n'est relancée (comptage des pannes de la boucle) que si TOUTES les
        positions ont échoué, au moins deux (panne générale). Avant, l'échec d'UNE seule position sur 13 annulait chaque cycle de
        décision : plus aucun achat, alors que les autres positions étaient vendues normalement. L'erreur isolée reste
        signalée : position « non protégée » notifiée, `erreurs_isolees` publié, aucun achat sur ce marché."""
        mode = ex.mode
        self._exits[mode] = []
        led = self._ledger(mode)
        px = self.prices_eur()
        equity = led.value_eur(px)
        cash = led.s.cash.get("EUR", ZERO)
        meta = self._kv_get(f"position_meta_{mode}", {}, mode)
        statuses: dict[str, dict[str, Any]] = {}
        first_error: Exception | None = None
        detenues0 = self.held_positions(mode)
        en_echec: dict[str, str] = {}
        for mk, h in detenues0.items():
            try:
                done = await self._manage_one(ex, mk, h, meta, statuses, equity, cash)
            except Exception as e:  # noqa: BLE001 — P1/P2 : jamais une position laissée « protégée » par défaut
                log.exception("gestion de position en échec", extra={"data": {"market": mk, "mode": mode}})
                first_error = first_error or e
                en_echec[mk] = type(e).__name__
                done = False
                statuses[mk] = self._unprotected("ERREUR", f"gestion en échec ({type(e).__name__}) : état du stop "
                                                 f"incertain ; {str(e)[:200]}")
            if done:
                self._archiver_suivi(mode, mk, meta.get(mk))
                meta.pop(mk, None)
        # PATCH 11 : position SOLDÉE hors de cette boucle (stop exécuté par l'échange ou le simulateur entre deux cycles) :
        # sa fiche est retirée dès que la clôture est confirmée par le journal (aucune quantité détenue) ET qu'aucun
        # achat n'est encore en attente sur ce marché. L'historique (exécutions, décision d'ouverture) est conservé.
        detenues = self.held_positions(mode)
        en_attente = {r["market"] for r in self.db.q(
            "SELECT DISTINCT market FROM intents WHERE mode=? AND side='buy' AND status IN "
            "('PENDING','SUBMITTING','UNKNOWN','new','partiallyFilled')", (mode,))}
        for mk in [m for m in meta if m not in detenues and m not in en_attente]:
            self._archiver_suivi(mode, mk, meta.get(mk))
            meta.pop(mk, None)
            statuses.pop(mk, None)
        self._kv_set(f"position_meta_{mode}", meta, mode)
        self._publish_protections(mode, statuses)
        self.erreurs_isolees["positions"] = {f"{mode}:{m}": e for m, e in en_echec.items()}
        self.erreurs_isolees["ms"] = self.clock.now_ms()
        if first_error is not None and len(en_echec) >= max(2, len(detenues0)):
            raise first_error            # panne GÉNÉRALE (toutes les positions, au moins 2) : comportement inchangé

    @staticmethod
    def _unprotected(state: str, reason: str) -> dict[str, Any]:
        return {"protege": False, "etat": state, "declencheur": None, "quantite_couverte": "0", "raison": reason[:300]}

    def _publish_protections(self, mode: str, statuses: dict[str, dict[str, Any]]) -> None:
        """Publie l'état des protections ; toute position non protégée est NOTIFIÉE, en simulation comme en réel
        (P3 : la simulation n'était notifiée que pour une sortie refusée)."""
        self.db.kv_set(f"protections_{mode}", statuses, self.clock.now_ms())
        unprotected = sorted(m for m, s in statuses.items() if not s["protege"] and s.get("alerte", True))
        if unprotected:
            label = "réelles" if mode == "real" else "simulées"
            self.notifier.notify("arret_protection", f"Positions {label} NON protégées : {unprotected}",
                                 dedup_key=f"unprot-{mode}-{','.join(unprotected)}")

    async def _manage_one(self, ex: ExecutionEngine, mk: str, h: HeldPosition, meta: dict[str, Any],
                          statuses: dict[str, dict[str, Any]], equity: Decimal, cash: Decimal) -> bool:
        """Une position : sortie éventuelle, puis protection. Renvoie True si la position est soldée."""
        mode = ex.mode
        st, df = self.states.get(mk), self.candles.get(mk)
        pm = self.protect[mode]
        h = self._securiser(mode, mk, h, st, meta)   # PATCH 30 : seuil de sécurisation des gains (jamais abaissé)
        if st is not None:
            dfs, _ = self._serie_decision(mk, df, self.clock.now_ms()) if df is not None else (None, {})
            p = self.decider.evaluate_exit(st.info, st, df, h, df_signal=dfs) if df is not None else None
            if (p is not None and p.action == "vendre" and p.reasons and p.reasons[0].startswith("stop atteint")
                    and ((meta.get(mk) or {}).get("securisation") or {}).get("seuil")
                    and h.stop >= D(str(meta[mk]["securisation"]["seuil"])) * D("0.999999")):
                p.reasons[0] = f"seuil de sécurisation des gains franchi ({h.stop})"
            hz = self._horizon_de(meta.get(mk, {}), h.strategy)
            if hz is not None and p is not None and p.action != "vendre":
                # PATCH 15 : position ouverte par une stratégie d'horizon -> invalidation et durée maximale comptées
                # dans l'unité de l'horizon, avec les règles du cycle complet (le stop reste chez l'échange)
                from .portfolio.decision import Proposal
                from .portfolio.observation import sortie_horizon
                obs = self._obs()
                d = obs.donnees(mk, df).get(hz.unite)
                sh = sortie_horizon(hz, h.strategy, d, h.entry_ts)
                if sh is not None:
                    p = Proposal(mk, sh[0], h.strategy, amount_base=st.info.round_amount(h.qty), reasons=[sh[1]])
            realloc = self._realloc[mode]
            if (mk in realloc and self.clock.now_ms() - int(realloc[mk].get("ts", 0)) < 3_600_000
                    and self.guardian.state in (State.SIMULATION, State.REAL)):
                from .portfolio.decision import Proposal
                p = Proposal(mk, "vendre", h.strategy, amount_base=st.info.round_amount(h.qty),
                             reasons=[f"réallocation au profit de {realloc[mk]['au_profit_de']}"])
                realloc.pop(mk)
            if p is not None and p.action != "vendre":
                self._exits[mode].append({"market": mk, "strategy": h.strategy, "action": p.action,
                                          "accepted": True, "reasons": list(p.reasons)})
            if p is not None and p.action == "vendre" and p.amount_base > 0:
                status, accepted, reasons = await self._protective_exit(ex, mk, st, h.strategy, "sortie", equity,
                                                                        cash, h.stop)
                self._record_decision(mode, p, accepted, p.reasons + reasons, False,
                                      self._derniere_intention_sortie.pop((mode, mk), None))
                self._exits[mode].append({"market": mk, "strategy": h.strategy, "action": "vendre",
                                          "accepted": bool(accepted or status == "DEJA_VENDUE"),
                                          "reasons": list(p.reasons + reasons)})
                if accepted or status == "DEJA_VENDUE":
                    return True
                if mk not in self.held_positions(mode):
                    return False
                # sortie impossible : la position reste protégée (stop conservé ou REPOSÉ ci-dessous)
                if h.stop <= 0:
                    statuses[mk] = self._unprotected("SORTIE_REFUSEE", "; ".join(reasons))
                    return False
        if mk not in ex.markets:
            statuses[mk] = self._unprotected("MARCHE_INCONNU", "marché absent de la cote : aucun stop possible")
            return False
        # P5 : sans niveau de stop calculable (méta perdue, bougies indisponibles), le stop éventuel est RELU ;
        # sinon la position est explicitement signalée (jamais ignorée en silence)
        ps = (await pm.ensure(mk, h.qty, h.stop, st.best_bid if st is not None else None) if h.stop > 0
              else await pm.status(mk, h.qty))
        statuses[mk] = {"protege": ps.protected, "etat": ps.state, "declencheur": fmt(ps.trigger) if ps.trigger
                        else None, "quantite_couverte": fmt(ps.covered_qty),
                        "raison": ps.reason if h.stop > 0 or ps.protected else
                        f"niveau de stop inconnu (méta ou bougies absentes) ; {ps.reason}",
                        # PATCH 19 : correspondance stop SOUHAITÉ (moteur) / stop ACCEPTÉ (échange) / quantité détenue
                        "stop_souhaite": fmt(h.stop) if h.stop > 0 else None, "quantite_detenue": fmt(h.qty)}
        if not ps.protected:
            statuses[mk].update(etat_petite_position(st, h.qty, ps))
            # PATCH 13 — RÉCUPÉRATION d'une position non protégeable (ex. TIA-EUR) : aucune protection valide n'a pu être
            # posée (état NONE après tentative) MAIS la vente intégrale est autorisée par Bitvavo (quantité et valeur au
            # moins égales aux minimums du marché, avec 1 % de marge) -> vente intégrale au marché, contrôlée par le
            # Guardian, une seule à la fois, délai de garde après un refus. Sinon : surveillance et nouvel essai au cycle
            # suivant (aussi après un redémarrage : tout est relu du journal). Jamais de renforcement ; rien n'est masqué.
            if (ps.state == "NONE" and "minimum" in ps.reason and h.stop > 0 and st is not None and st.best_bid
                    and h.qty >= st.info.min_order_base
                    and h.qty * st.best_bid >= st.info.min_order_quote * D("1.01")):
                status, accepted, reasons = await self._protective_exit(ex, mk, st, h.strategy, "recuperation", equity,
                                                                        cash, h.stop)
                from .portfolio.decision import Proposal
                self._record_decision(mode, Proposal(mk, "vendre", h.strategy, amount_base=st.info.round_amount(h.qty),
                                                     reasons=["récupération : aucune protection valide possible, vente "
                                                              "intégrale autorisée"]), accepted, reasons, False,
                                      self._derniere_intention_sortie.pop((mode, mk), None))
                if accepted or status == "DEJA_VENDUE":
                    self.notifier.notify("arret_protection", f"Position {mode} {mk} sans protection possible : vendue "
                                         "intégralement (procédure de récupération)", dedup_key=f"recup-{mode}-{mk}")
                    statuses.pop(mk, None)
                    return True
                statuses[mk]["raison"] = (statuses[mk].get("raison", "") + " ; vente intégrale tentée : "
                                          + "; ".join(reasons))[:300]
            statuses[mk]["verifie_ms"] = self.clock.now_ms()  # dernière vérification (surveillance continue)
        if st is None and not ps.protected:
            statuses[mk]["raison"] = f"aucune donnée de marché ; {statuses[mk]['raison']}"
        return False

    def _audit_protections(self) -> None:
        """Filet de sécurité appelé à la fin de CHAQUE cycle, y compris quand il se termine par une exception
        (P1, P4) : sans accès réseau, une position affichée « protégée » dont le stop n'est plus actif — journal
        (réel) ou simulateur papier (absent après un redémarrage tant qu'aucun cycle n'a abouti) — est marquée
        non protégée ; toute position non protégée est notifiée. Ne relève jamais une position en « protégée »."""
        modes = ["simulation"] + (["real"] if self.real_exec is not None else [])
        for mode in modes:
            try:
                held = self.held_positions(mode)
                statuses = dict(self.db.kv_get(f"protections_{mode}", {}) or {})
                changed = False
                for mk, h in held.items():
                    s = statuses.get(mk)
                    if s is not None and not s.get("protege"):
                        continue
                    if s is not None and self._stop_live(mode, mk, h.qty):
                        continue
                    statuses[mk] = self._unprotected(
                        "STOP_ABSENT" if s is not None else "NON_EVALUEE",
                        "aucun stop actif constaté en fin de cycle" if s is not None else
                        "position non évaluée par la gestion des protections")
                    changed = True
                for mk in [m for m in statuses if m not in held]:
                    statuses.pop(mk)
                    changed = True
                if changed or any(not s.get("protege") for s in statuses.values()):
                    self._publish_protections(mode, statuses)
            except Exception:  # noqa: BLE001 — le filet ne doit jamais masquer l'erreur d'origine
                log.exception("audit des protections impossible", extra={"data": {"mode": mode}})

    def regles_securisation(self) -> Any:
        from .execution import securisation as SG
        return SG.Regles(frais=float(self.fee_taker))

    def _securiser(self, mode: str, mk: str, h: HeldPosition, st: MarketState | None,
                   meta: dict[str, Any]) -> HeldPosition:
        """PATCH 30 — met à jour le suivi de sécurisation des gains de la position (plus haut vendable, gains maximaux,
        seuil) et renvoie la position avec le stop EFFECTIF = max(stop initial, seuil) si la sécurisation est active
        pour ce mode. Le suivi est enregistré dans ``position_meta`` (survit au redémarrage) ; le seuil n'est jamais
        abaissé. Donnée de marché périmée ou absente : le seuil déjà acquis est conservé, rien n'est recalculé."""
        from dataclasses import replace

        from .execution import securisation as SG
        from .market_data.universe import data_age_ms
        reglage = self.s.securisation_gains
        if reglage == "arret" or h.avg_cost <= 0:
            return h
        md = meta.get(mk)
        if md is None:
            md = meta[mk] = {"entry_ts": h.entry_ts, "strategy": h.strategy, "stop": str(h.stop)}
        r = self.regles_securisation()
        etat = md.get("securisation")
        now = self.clock.now_ms()
        stop_init = float(md.get("stop_initial") or h.stop or 0)
        md.setdefault("stop_initial", str(h.stop))
        md["cout_unitaire"] = str(h.avg_cost)
        frais_ok = st is not None and st.best_bid is not None and st.best_bid > 0
        if frais_ok and data_age_ms(st, now, getattr(self, "clock_skew_ms", 0) or 0) <= 60_000:
            sigma = None
            b5 = self._barres_5m(mk)
            if b5 is not None and len(b5) >= 49:
                import numpy as np
                c = b5["close"].to_numpy(float)[-49:]
                s = float(np.std(np.diff(np.log(c))))
                sigma = s if s > 0 else None
            spread = (float(st.best_ask / st.best_bid - 1) if st.best_ask is not None and st.best_ask > st.best_bid
                      else None)
            entree = float(h.avg_cost) * (1 - float(self.fee_taker))   # prix moyen hors frais d'achat
            etat, _, raisons = SG.mettre_a_jour(etat, entree=entree, stop_initial=stop_init, prix=float(st.best_bid),
                                                now_ms=now, r=r, sigma=sigma, spread=spread,
                                                cout_unitaire=float(h.avg_cost))
            md["securisation"] = etat
            if raisons and any(x.startswith(("seuil posé", "seuil relevé", "sécurisation activée")) for x in raisons):
                log.info("sécurisation des gains", extra={"data": {"mode": mode, "market": mk, "raisons": raisons}})
        seuil = (etat or {}).get("seuil")
        if not seuil or reglage != "simulation" or mode != "simulation":
            return h
        eff = max(h.stop, D(str(seuil)))
        if st is not None:
            eff = st.info.round_price(eff) if hasattr(st.info, "round_price") else eff
            eff = max(h.stop, eff)
        md["stop_securise"] = str(eff)
        return replace(h, stop=eff)

    def _stop_live(self, mode: str, mk: str, qty: Decimal) -> bool:
        m = self.markets.get(mk)
        need = (m.round_amount(qty) - m.min_order_base) if m is not None else qty
        if mode == "simulation":
            if self.paper is None:  # simulateur pas encore reconstruit : ses ordres n'existent plus
                return False
            return any(o.market == mk and o.side == "sell" and o.order_type.startswith("stopLoss")
                       and o.status == "awaitingTrigger" and o.amount is not None and o.amount - o.filled_amount >= need
                       for o in self.paper.orders.values())
        rows = self.db.q("SELECT reserved_base FROM intents WHERE mode='real' AND market=? AND side='sell' AND "
                         "order_type IN ('stopLoss','stopLossLimit') AND status='awaitingTrigger' AND "
                         "exchange_order_id IS NOT NULL", (mk,))
        return any(D(r["reserved_base"] or 0) >= need for r in rows)

    async def decide(self, seulement: set[str] | None = None, reactif: bool = False) -> None:
        """Cycle de décision. PATCH 23 (complément) : `seulement` = réévaluation IMMÉDIATE de quelques marchés
        (mouvement significatif reçu du WebSocket) : mêmes règles, même garde, mêmes protections, mêmes contrôles du
        Guardian ; seule la série de décision change (bougie d'une heure se terminant MAINTENANT, en formation,
        signalée comme telle). Aucune publication globale (scanner, explication) n'est écrasée par une réévaluation."""
        ex = self.exec
        assert ex is not None
        mode = ex.mode
        now = self.clock.now_ms()
        led = self._ledger(mode)
        px = self.prices_eur()
        equity = led.value_eur(px)
        cash = led.s.cash.get("EUR", ZERO)
        auth: AuthCapital | None = None
        if mode == "real":
            # phase 5 : dimensionnement sur min(journal, soldes Bitvavo authentifiés) ; écart ou soldes
            # invérifiables => equity/trésorerie nulles ET veto du Guardian (aucun achat ; ventes permises)
            auth = await self.authenticated_capital()
            equity, cash = auth.sizing(equity, cash)
        auth_spent = ZERO
        held = self.held_positions(mode)
        meta = self._kv_get(f"position_meta_{mode}", {}, mode)
        returns = {m: df["close"].pct_change() for m, df in self.candles.items()}
        # PATCH 25 : gestion AUTOMATIQUE du risque en simulation (profils supprimés) ; le réel garde les paramètres
        # d'origine
        profil = None
        risque_auto = mode == "simulation"
        filtres = set(self.db.kv_get("filtres_actifs_simulation", []) or []) if mode == "simulation" else None
        exp_ctx = self._contexte_experimental(mode, held, meta, now, reactif)   # PATCH 25 (None par défaut)
        # PATCH 27 : l'autorisation du PROPRIÉTAIRE ouvre seulement les stratégies expérimentales MS_moyen et MS_pre ;
        # la règle de mutualisation du PATCH 25 (déficitaire au laboratoire) reste soumise à la validation du laboratoire
        exp_p25 = None if self.autorisation_experimentale() == "proprietaire" else exp_ctx
        xp_ctx = self._contexte_exploration(mode, held, meta)   # PATCH 29 (None par défaut)
        scanner = []
        entrees: list[dict[str, Any]] = []
        rt_cost = float(2 * self.fee_taker)
        # PATCH 15 : seuil statistique corrigé des tests multiples (stratégies × marchés examinés à chaque cycle)
        from .strategies.cycle import seuil_tests_multiples
        seuil_t = seuil_tests_multiples(max(1, len(self.decider.strategies) * len(self.states)))
        derniers_achats = dict(self.db.kv_get(f"derniers_achats_{mode}", {}) or {})
        t_decide = time.monotonic()
        candidats: list[dict[str, Any]] = []
        analyse_echec: dict[str, str] = {}
        for mk, st in self.states.items():
            if seulement is not None and mk not in seulement:
                continue
            # PATCH 23 (refonte) : la boucle asyncio reprend la main entre deux marchés (flux WebSocket, surveillance à la
            # seconde, vigie) : à chaque bougie 5 min, tous les marchés sont réévalués sans bloquer plusieurs secondes
            if seulement is None:
                await asyncio.sleep(0)
            el = check_eligibility(st, self.limits, now, self.s.quote_currency, self.clock_skew_ms)
            if reactif and el.eligible:
                frein = self._frein_enchainement(mode, mk, now)
                if frein:
                    el.eligible = False
                    el.reasons.append(frein)
            ws = self.ws_feed.status(mk, st.best_bid, st.best_ask, now) if self.ws_feed is not None else None
            if ws in WS_BLOCKING:  # carnet WS désynchronisé, incohérent avec le REST, ou échange en retard (phase 8)
                el.eligible = False
                el.reasons.append(f"flux WebSocket : {ws}")
            row: dict[str, Any] = {"market": mk, "eligible": el.eligible, "reasons": el.reasons,
                                   "spread_bps": float(spread_bps(st.best_bid, st.best_ask) or 0),
                                   "volume_24h_eur": float(st.quote_volume_24h), **display_fields(st, self.candles.get(mk))}
            df = self.candles.get(mk)
            if el.eligible and f"{mode}:{mk}" in self.erreurs_isolees["positions"]:
                # PATCH 18 (P0) : gestion de la position de ce marché en échec ce cycle -> aucun achat SUR CE MARCHÉ
                el.eligible = False
                el.reasons.append("gestion de la position en échec ce cycle : aucun achat sur ce marché")
                row["eligible"], row["reasons"] = False, el.reasons
            if el.eligible and df is not None and int(df.index[-1]) + 2 * INTERVAL_MS <= now:
                # PATCH 16 (P0) : dernière bougie horaire clôturée pas encore relue -> aucune décision sur données en retard
                el.eligible = False
                el.reasons.append("bougies horaires en retard (relecture en cours) : aucune décision")
                row["eligible"], row["reasons"] = False, el.reasons
            if el.eligible and df is not None:
                try:
                    ob = self.paper.books.get(mk) if self.paper else None
                    depth = ob.depth_quote("asks", D(50)) if ob else ZERO
                    held_rets = {h: returns[h] for h in held if h in returns and h != mk}
                    # exposition ENGAGÉE pour le dimensionnement : positions du journal + achats encore en attente
                    # (phase 6 ; l'exécuteur refait ce calcul de façon atomique au contrôle)
                    committed = self._exposure(mode, px) + ex.pending_buy_quote()
                    t_mk = time.perf_counter()
                    dfs, serie = self._serie_decision(mk, df, now)   # PATCH 23 (refonte) : série de décision
                    t_sig = time.perf_counter()
                    if reactif:                                       # PATCH 25 : étapes mesurées séparément
                        self._etapes["indicateurs"] = round((t_sig - t_mk) * 1000, 3)
                    props = self.decider.evaluate_entry(st.info, st, df, equity, cash, committed, held.get(mk), depth,
                                                        held_returns=held_rets, profil=profil, filtres=filtres,
                                                        seuil_t=seuil_t, dernier_achat=derniers_achats.get(mk),
                                                        df_signal=dfs, risque_auto=risque_auto,
                                                        experimental=exp_p25, exploration=xp_ctx)
                    serie["duree_calcul_ms"] = round((time.perf_counter() - t_mk) * 1000, 2)
                    if reactif:
                        self._etapes["signal_et_decision"] = round((time.perf_counter() - t_sig) * 1000, 3)
                    dfd = dfs if dfs is not None else df
                    row["serie_decision"] = serie.get("serie")
                    pil = self._piliers(mk, df, rt_cost)
                    if pil.get("disponible"):
                        row["piliers"] = {k: pil[k]["lecture"] for k in ("technique", "statistique", "historique")}
                        row["piliers"]["synthese"] = pil["synthese"]["lecture"]
                    for p in props:
                        row.setdefault("propositions", []).append({"strategy": p.strategy, "action": p.action,
                                                                   "risk": p.risk, "confidence": p.confidence,
                                                                   "edge": p.edge, "reasons": p.reasons,
                                                                   "label": "estimation non calibrée"})
                        ent = {"market": mk, "strategy": p.strategy, "action": p.action, "accepted": False,
                               "reasons": list(p.reasons), "risk": p.risk, "edge": p.edge, "confidence": p.confidence,
                               "objectifs": p.details.get("objectifs"),
                               # PATCH 23 : contexte CONNU à la décision, pour le suivi expérimental des refus
                               "bougie_ms": int(dfd.index[-1]), "prix_achat": float(st.best_ask or 0) or None,
                               "prix_vente": float(st.best_bid or 0) or None,
                               "indicateurs": {k: v for k, v in p.details.items()
                                               if isinstance(v, (int, float, str)) or v is None},
                               # PATCH 23 (refonte) : journal de décision (heure exacte, horizons, âge des données)
                               "decision_ms": now, "serie": serie,
                               "age_donnees_s": round((now - int(serie.get("ancrage_ms") or
                                                                 serie["bougie_horaire_fin_ms"])) / 1000, 1)}
                        p.details["serie_decision"] = {k: v for k, v in serie.items() if k != "horizons"}
                        p.details["horizons_courts"] = serie.get("horizons")
                        entrees.append(ent)
                        if p.action != "acheter":
                            if p.strategy != "-":
                                self._record_decision(mode, p, False, p.reasons, True)
                                if p.details.get("contrainte_liante") == "disponible_apres_reserve" and held:
                                    self._consider_reallocation(mode, p, held)
                            continue
                        # PATCH 16 (P0) : aucun ordre ici. Toutes les opportunités du cycle sont d'abord évaluées, puis
                        # CLASSÉES (ci-dessous) : la trésorerie va aux meilleures, plus à l'ordre alphabétique de la cote.
                        candidats.append({"market": mk, "st": st, "p": p, "ent": ent, "cash_eval": cash,
                                          "args": (st.info, st, df, depth, held_rets, dfs)})
                except Exception as e:  # noqa: BLE001
                    # PATCH 18 (P0) : une analyse en échec sur UN marché (donnée dégénérée, calcul impossible) annulait tout
                    # le cycle de décision : aucun achat sur aucun marché. Ce marché est refusé, motif publié ; les autres
                    # sont décidés normalement.
                    log.exception("analyse d'un marché en échec", extra={"data": {"market": mk}})
                    analyse_echec[mk] = type(e).__name__
                    row["eligible"] = False
                    row["reasons"] = list(el.reasons) + [f"analyse impossible ce cycle ({type(e).__name__}) : aucune décision "
                                                         "sur ce marché"]
                    row.pop("propositions", None)
                    candidats = [c for c in candidats if c["market"] != mk]
                    entrees = [x for x in entrees if x["market"] != mk]
            scanner.append(row)
        if seulement is None and exp_ctx is not None:
            # PATCH 27 : stratégies expérimentales autorisées par le propriétaire (MS_moyen, MS_pre), simulation
            await self._candidats_strategies_exp(mode, now, held, meta, equity, cash, exp_ctx, candidats, entrees)
        elif seulement is None and mode == "simulation":
            await self._suivre_sorties_exp(now, held, meta)
        # ---- PATCH 16 (P0) : classement de TOUTES les opportunités avant d'engager le capital
        # Une seule entrée par marché et par cycle : la meilleure proposition du marché. Clé de classement : borne basse
        # prudente de l'espérance nette du cycle complet (frais, écart, glissement déduits), puis statistique t.
        meilleur: dict[str, dict[str, Any]] = {}
        for c in candidats:
            b = meilleur.get(c["market"])
            if b is None or rang_opportunite(c["p"]) > rang_opportunite(b["p"]):
                meilleur[c["market"]] = c
        ordre = sorted(meilleur.values(), key=lambda c: rang_opportunite(c["p"]), reverse=True)
        if ordre and self.clock.now_ms() - self._carnets_lus_ms > PRICES_DURING_LONG_WORK_MS:
            # PATCH 18 (P0) : depuis le classement (PATCH 16), les achats sont soumis APRÈS l'analyse de TOUS les marchés.
            # Mesuré sur données réelles : 14 à 20 s par cycle (434 marchés, 175 éligibles), davantage sur un serveur
            # chargé. Au-delà de 15 s, CHAQUE achat trouvé était refusé par le Guardian (« donnée périmée ») alors que
            # les ventes, qui tolèrent 120 s, continuaient. Les carnets sont RELUS juste avant de soumettre : le seuil
            # de fraîcheur du Guardian est inchangé ; si la relecture échoue, les achats restent refusés.
            try:
                await self.refresh_tickers()
            except Exception as e:  # noqa: BLE001
                self._echec_carnets = True
                log.warning("carnets non relus avant les achats : achats refusés ce cycle",
                            extra={"data": {"err": type(e).__name__}})
            px = self.prices_eur()
        for rang, c in enumerate(ordre, 1):
            mk, st, p, ent = c["market"], c["st"], c["p"], c["ent"]
            p.details["rang_classement"] = rang
            ent["rang"] = rang
            if cash < c["cash_eval"]:
                # trésorerie déjà engagée par une opportunité mieux classée : montant RECALCULÉ sur ce qui reste
                info, st_, df_, depth_, held_rets_, dfs_ = c["args"]
                committed = self._exposure(mode, px) + ex.pending_buy_quote()
                nouv = [q for q in self.decider.evaluate_entry(
                    info, st_, df_, equity, cash, committed, held.get(mk), depth_, held_returns=held_rets_, profil=profil,
                    filtres=filtres, seuil_t=seuil_t, dernier_achat=derniers_achats.get(mk), df_signal=dfs_,
                    risque_auto=risque_auto, experimental=exp_p25, exploration=xp_ctx)
                    if q.strategy == p.strategy]
                if not nouv or nouv[0].action != "acheter":
                    motifs = (nouv[0].reasons if nouv else []) + [f"classée {rang}e : trésorerie engagée par de meilleures "
                                                              "opportunités de ce cycle"]
                    self._record_decision(mode, p, False, motifs, True)
                    ent["reasons"] = list(motifs)
                    continue
                nouv[0].details["rang_classement"] = rang
                p = nouv[0]
            incoherence = invariants_achat(p) or stop_sous_le_marche(p, st.best_ask, st.last_price)
            if incoherence:
                # PATCH 19 (P0) : garde-fou final — une proposition qui ne respecte pas les invariants de décision
                # (espérance > 0, t ≥ seuil, perte au stop dans le budget) n'est JAMAIS soumise, quelle qu'en soit la cause
                log.error("achat incohérent refusé", extra={"data": {"market": mk, "motif": incoherence}})
                self._record_decision(mode, p, False, p.reasons + [f"incohérence : {incoherence}"], True)
                ent["reasons"] = list(p.reasons) + [f"incohérence : {incoherence}"]
                continue
            # PATCH 21 — surveillance des baleines (EXPÉRIMENTAL) : contexte enregistré dans la trace de chaque achat ; en
            # mode « filtre_simulation » et en SIMULATION seulement, un achat sur un marché en distribution est REFUSÉ.
            # Le module ne peut jamais déclencher, avancer ni agrandir un achat ; le réel n'est jamais filtré.
            try:
                avis = self.baleines.avis_achat(mk, self.clock.now_ms(), mode)
            except Exception:  # noqa: BLE001 — une observation en échec ne bloque ni ne force aucun achat
                avis = None
            if avis is not None:
                p.details["baleines"] = avis
                if avis["refuse"] and mode == "simulation":
                    motif = (f"filtre expérimental des baleines : distribution sur 1 h (solde {avis['solde_1h_eur']:.0f} €, "
                             f"{avis['ordres_1h']} ordres) : achat refusé (simulation)")
                    self._record_decision(mode, p, False, p.reasons + [motif], True)
                    ent["reasons"] = list(p.reasons) + [motif]
                    continue
            # exposition RECALCULÉE depuis le journal (un achat rempli dans ce cycle y figure déjà) ;
            # l'exécuteur ajoute les achats encore en attente dans sa transaction
            t_chk = time.perf_counter()
            chk = self._check(st, "buy", p.amount_quote, True, equity, cash,
                              self._exposure(mode, px) + p.amount_quote, mode)
            if reactif:
                self._etapes["controles_prealables"] = round((time.perf_counter() - t_chk) * 1000, 3)
            if mode == "real":
                self._apply_auth(chk, auth)
                if chk.authenticated_cash is not None:
                    chk.authenticated_cash -= auth_spent  # achats déjà acceptés dans ce cycle
            chk.reinforcement_of_loser = mk in held and (st.last_price or ZERO) < held[mk].avg_cost
            req = OrderRequest(mk, "buy", p.order_type,
                               amount_quote=p.amount_quote if p.order_type == "market" else None,
                               amount=(p.amount_quote / p.limit_price) if p.order_type == "limit" and p.limit_price else None,
                               price=p.limit_price, post_only=p.post_only, strategy=p.strategy, check=chk,
                               purpose="entree")
            t_ordre = time.perf_counter()
            r = await ex.submit(req, cash)
            self.lat_ordre_ms.append((time.perf_counter() - t_ordre) * 1000)   # latence d'exécution (hors réseau marché)
            if reactif:   # PATCH 25 : contrôle indépendant du Guardian + journal + exécution fictive
                self._etapes["guardian_et_execution"] = round((time.perf_counter() - t_ordre) * 1000, 3)
            if reactif:
                p.details["reevaluation_immediate"] = True
            self._record_decision(mode, p, r.accepted, p.reasons + r.reasons, False, r.intent_id)
            ent["accepted"], ent["reasons"] = bool(r.accepted), list(p.reasons + r.reasons)
            if r.accepted:
                self._achats_du_cycle = getattr(self, "_achats_du_cycle", 0) + 1
                self._noter_entree(meta, mk, now, p, r.intent_id)
                self._archiver_ouverture(mode, mk, now, p, r.intent_id)
                if (p.details.get("experimental") or {}).get("type") == "exploration":
                    self._journaliser_exploration(mk, now, p, r.intent_id)
                    for ctx_ in (xp_ctx, exp_ctx):            # budget et positions COMMUNS de ce cycle
                        if ctx_ is not None:
                            ctx_.engage += p.amount_quote
                            ctx_.positions += 1
                elif p.details.get("experimental") is not None and exp_ctx is not None:
                    self._journaliser_experimental(mk, now, p, r.intent_id)
                    exp_ctx.engage += p.amount_quote          # budget et nombre de positions de CE cycle
                    exp_ctx.positions += 1
                    if xp_ctx is not None:
                        xp_ctx.engage += p.amount_quote
                        xp_ctx.positions += 1
                cash -= p.amount_quote
                auth_spent += p.amount_quote
        self._kv_set(f"position_meta_{mode}", meta, mode)
        if mode == "simulation":                  # PATCH 29 : chaque opportunité acceptée ou refusée, journalisée
            for e_ in entrees:
                try:
                    self.journal_decisions.ouvrir(e_, now, e_.get("prix_achat"))
                except Exception:  # noqa: BLE001 — observation seulement
                    log.warning("journal d'apprentissage : entrée ignorée", exc_info=True)
        if seulement is not None:
            self._derniere_reevaluation = {"entrees": entrees, "scanner": scanner}
            if any(e.get("accepted") for e in entrees):
                self._remplis_hors_cycle = True   # protection posée et relue par la boucle principale, aussitôt
                self.reveiller()
            return
        self._journal_cadence(mode, now, entrees, scanner)
        self.db.kv_set("scanner", {"ts": now, "rows": scanner}, now)
        self.erreurs_isolees["analyse"] = analyse_echec
        self.cycles_decision += 1
        self._debuts_decide.append(now)          # PATCH 28 : cadence RÉELLE des cycles complets (mesurée)
        self.dernier_decide_ms = now
        self.duree_decide_ms = int((time.monotonic() - t_decide) * 1000)
        self.last_decision_ms = now
        self._publish_explanation(mode, now, scanner, entrees, equity, px)

    # ------------------------------------------------------------ PATCH 23 (complément) : réactivité en temps réel
    def _signaler(self, mk: str, ev: dict[str, Any]) -> None:
        """Marché à réévaluer tout de suite. La première réception en attente est conservée (latence mesurée depuis
        elle) ; le consommateur est réveillé immédiatement."""
        if mk not in self.states:
            return
        old = self._file_reactive.get(mk)
        if old is None or ev.get("priorite", 1) < old.get("priorite", 1):
            self._file_reactive[mk] = {**ev, "_t0": (old or ev).get("_t0", ev.get("_t0"))}
        ev_r = getattr(self, "_reveil_reactif", None)
        if ev_r is not None:
            ev_r.set()

    def _frein_enchainement(self, mode: str, mk: str, now: int) -> str | None:
        """Anti-enchaînement (réévaluations immédiates) : aucun nouvel achat sur un marché ayant un achat en attente
        ou une exécution (achat OU vente) depuis moins de ANTI_ENCHAINEMENT_MS. Le cycle normal garde ses règles."""
        r = self.db.one("SELECT COUNT(*) n FROM intents WHERE mode=? AND market=? AND side='buy' AND status IN "
                        "('PENDING','SUBMITTING','UNKNOWN','new','partiallyFilled')", (mode, mk))
        if r and int(r["n"]):
            return "réévaluation immédiate : un achat est déjà en attente sur ce marché"
        r = self.db.one("SELECT MAX(ts) t FROM fills WHERE mode=? AND market=?", (mode, mk))
        if r and r["t"] is not None and now - int(r["t"]) < ANTI_ENCHAINEMENT_MS:
            return (f"réévaluation immédiate : dernière exécution il y a {(now - int(r['t'])) // 1000} s "
                    f"(< {ANTI_ENCHAINEMENT_MS // 60_000} min) : pas d'enchaînement d'ordres")
        return None

    def marquer_changements(self) -> None:
        """Chaque seconde : positions détenues dont le prix a bougé -> réévaluées (priorité) ; autres marchés du flux
        dont le prix a bougé -> réévalués dans la limite du budget de calcul (BUDGET_REACTIF_MS par seconde)."""
        if self.reactivite != "evenementielle":
            return
        detenues = set(self.held_positions(self.exec.mode)) if self.exec is not None else set()
        for mk, e in self.reacteur.marches.items():
            if e.px is None or self._px_evalue.get(mk) == e.px or mk in self._file_reactive:
                continue
            self._signaler(mk, {"market": mk, "motif": "position détenue : prix modifié" if mk in detenues
                                else "prix modifié", "priorite": 0 if mk in detenues else 2,
                                "_t0": time.perf_counter(), "recu_ms": self.clock.now_ms()})

    async def traiter_reactif(self, budget_ms: float = 0.0) -> int:
        """Réévalue les marchés signalés : positions détenues d'abord, puis mouvements significatifs, puis simples
        changements de prix (ceux-ci dans la limite de `budget_ms` de calcul, le reste attend la seconde suivante).
        Renvoie le nombre de marchés évalués."""
        if not self._file_reactive or self.exec is None or self.guardian.state not in (State.SIMULATION, State.REAL):
            return 0
        budget = budget_ms or BUDGET_REACTIF_MS
        t_debut = time.perf_counter()
        n = 0
        ordre = sorted(self._file_reactive.values(), key=lambda x: (x.get("priorite", 1), x.get("_t0", 0)))
        for ev in ordre:
            mk = ev["market"]
            if ev.get("priorite", 1) >= 2 and (time.perf_counter() - t_debut) * 1000 >= budget:
                break                                       # changements simples : budget atteint, suite à la seconde
            self._file_reactive.pop(mk, None)
            t_demande = time.perf_counter()
            async with self._verrou_decision:
                t0 = time.perf_counter()
                if ev.get("_t0"):
                    self.lat_interne_ms.append((t0 - ev["_t0"]) * 1000)
                # PATCH 25 : décomposition de la latence (réception, file d'attente, attente du cycle de décision,
                # indicateurs, signal et décision, contrôles, Guardian et exécution fictive)
                self._etapes = {"file_attente": round((t_demande - ev["_t0"]) * 1000, 3) if ev.get("_t0") else None,
                                "attente_cycle_decision": round((t0 - t_demande) * 1000, 3)}
                if ev.get("ts_echange_ms") and ev.get("recu_ms"):
                    self._etapes["reception"] = max(0, int(ev["recu_ms"]) - int(ev["ts_echange_ms"]))
                try:
                    res = await self._reevaluer(mk, ev)
                except Exception as e:  # noqa: BLE001 — une réévaluation en échec n'arrête rien (cycle normal intact)
                    log.warning("réévaluation immédiate en échec", extra={"data": {"market": mk, "err": type(e).__name__}})
                    res = {"resultat": f"échec ({type(e).__name__})"}
                duree = (time.perf_counter() - t0) * 1000
                etapes = dict(self._etapes)
                self._etapes = {}
                if isinstance(res, dict):
                    res["etapes_ms"] = etapes
                for k_, v_ in etapes.items():
                    if isinstance(v_, (int, float)):
                        self.lat_etapes_ms.setdefault(k_, deque(maxlen=2000)).append(float(v_))
            self.lat_evaluation_ms.append(duree)
            self.evaluations_reactives += 1
            st = self.reacteur.marches.get(mk)
            if st is not None and st.px:
                self._px_evalue[mk] = st.px
            n += 1
            if ev.get("sens") == "hausse" and not str(res.get("resultat", "")).startswith(("position", "vente")):
                from .analyse.contrefactuel import atr_1h
                self.manquees.ouvrir(ev, res, self.clock.now_ms(),
                                     round((t0 - ev["_t0"]) * 1000, 2) if ev.get("_t0") else None,
                                     atr=atr_1h(self.candles.get(mk)))
            if ev.get("priorite", 1) < 2 or res.get("resultat") != "aucun signal":
                self._journal_reactif.append({
                    "ts": self.clock.now_ms(), "marche": mk, "motif": ev.get("motif"), "sens": ev.get("sens"),
                    "variation_10s": ev.get("variation_10s"), "spread_bps": ev.get("spread_bps"),
                    "latence_interne_ms": round((t0 - ev["_t0"]) * 1000, 2) if ev.get("_t0") else None,
                    "duree_evaluation_ms": round(duree, 2), **res})
        return n

    async def _reevaluer(self, mk: str, ev: dict[str, Any]) -> dict[str, Any]:
        ex = self.exec
        assert ex is not None
        mode = ex.mode
        now = self.clock.now_ms()
        st, df = self.states.get(mk), self.candles.get(mk)
        if st is None or df is None:
            return {"resultat": "historique horaire absent : pas de décision"}
        self._prix_depuis_flux(mk, st)
        self._formation = True
        try:
            held = self.held_positions(mode)
            if mk in held:
                # PATCH 30 : seuil de sécurisation relevé dès que le prix bouge (sans attendre la clôture d'une bougie) ;
                # enregistré seulement quand le seuil change (le cycle principal enregistre le reste)
                meta = self._kv_get(f"position_meta_{mode}", {}, mode)
                avant = ((meta.get(mk) or {}).get("securisation") or {}).get("seuil")
                h = self._securiser(mode, mk, held[mk], st, meta)
                if ((meta.get(mk) or {}).get("securisation") or {}).get("seuil") != avant and not self.writes_suspended:
                    self._kv_set(f"position_meta_{mode}", meta, mode)
                dfs, serie = self._serie_decision(mk, df, now)
                p = self.decider.evaluate_exit(st.info, st, df, h, df_signal=dfs)
                if p.action != "vendre":
                    return {"resultat": "position conservée", "raisons": p.reasons[-2:], "serie": serie.get("serie")}
                led = self._ledger(mode)
                equity = led.value_eur(self.prices_eur())
                cash = led.s.cash.get("EUR", ZERO)
                status, accepted, reasons = await self._protective_exit(ex, mk, st, h.strategy, "sortie", equity,
                                                                        cash, h.stop)
                p.details["reevaluation_immediate"] = True
                self._record_decision(mode, p, accepted, p.reasons + reasons, False,
                                      self._derniere_intention_sortie.pop((mode, mk), None))
                self._remplis_hors_cycle = True    # état des protections et fiche relus par la boucle principale
                self.reveiller()
                return {"resultat": "vente acceptée" if accepted else "vente refusée",
                        "raisons": (p.reasons + reasons)[-3:], "serie": serie.get("serie")}
            await self.decide(seulement={mk}, reactif=True)
            r = getattr(self, "_derniere_reevaluation", {}) or {}
            ents = [e for e in r.get("entrees", []) if e.get("strategy") not in (None, "-")]
            row: dict[str, Any] = next((x for x in r.get("scanner", []) if x["market"] == mk), {})
            if any(e.get("accepted") for e in ents):
                return {"resultat": "achat accepté", "serie": row.get("serie_decision"),
                        "raisons": next(e["reasons"] for e in ents if e.get("accepted"))[-3:]}
            if not row.get("eligible", True):
                return {"resultat": "non éligible", "raisons": list(row.get("reasons") or [])[-2:]}
            if ents:
                return {"resultat": "signal refusé", "serie": row.get("serie_decision"),
                        "raisons": list(ents[0].get("reasons") or [])[-2:]}
            return {"resultat": "aucun signal", "serie": row.get("serie_decision")}
        finally:
            self._formation = False

    def _prix_depuis_flux(self, mk: str, st: MarketState) -> None:
        """Meilleurs prix du carnet WebSocket (synchronisé) pour la réévaluation immédiate ; sinon ceux du dernier
        relevé REST (le Guardian refuse de toute façon une donnée périmée)."""
        feed = self.ws_feed
        if feed is None or mk not in feed.markets:
            return
        mf = feed.markets[mk]
        if mf.resync_pending or not mf.last_received_ms:
            return
        if feed.status(mk, st.best_bid, st.best_ask, self.clock.now_ms()) in WS_BLOCKING:
            return
        b, a = mf.book.best_bid(), mf.book.best_ask()
        if b and a and b < a:
            st.best_bid, st.best_ask = b, a
            # carnet WebSocket synchronisé : réception et horodatage de l'échange RÉELS de cette mise à jour (le contrôle
            # de fraîcheur du Guardian s'applique tel quel)
            st.ts_received_ms = max(st.ts_received_ms, mf.last_received_ms)
            if mf.last_exchange_ms:
                st.ts_market_ms = max(st.ts_market_ms, mf.last_exchange_ms)

    def _prix_vendable(self, mk: str) -> tuple[float, int] | None:
        """PATCH 29 : meilleure offre d'achat et heure de RÉCEPTION (jamais un prix sans horodatage)."""
        st = self.states.get(mk)
        if st is None or st.best_bid is None or not st.ts_received_ms:
            return None
        return float(st.best_bid), int(st.ts_received_ms)

    def observer_decisions(self) -> None:
        """PATCH 29 : relevés 1/5/15/30/60 min du journal d'apprentissage ; publication bornée (toutes les 60 s).
        Observation seulement : jamais bloquant, ne modifie aucune décision."""
        try:
            now = self.clock.now_ms()
            self.journal_decisions.observer(now, self._prix_vendable)
            if now - self._journal_decisions_pub >= 60_000:
                from .analyse import journal_decisions as JD

                self._journal_decisions_pub = now
                self.db.kv_set(JD.CLE, {"ts": now, **self.journal_decisions.resume()}, now)
                self.db.kv_set(f"{JD.CLE}_etat", self.journal_decisions.etat(), now)
        except Exception:  # noqa: BLE001
            log.warning("journal d'apprentissage des décisions : relevé ignoré", exc_info=True)

    def publier_reactivite(self) -> None:
        from .analyse.reactif import quantile as qt

        def stats(x: deque[float]) -> dict[str, Any]:
            v = list(x)
            med, p95, p99 = qt(v, 0.5), qt(v, 0.95), qt(v, 0.99)
            return {"n": len(v), "mediane": round(med, 2) if med is not None else None,
                    "p95": round(p95, 2) if p95 is not None else None,
                    "p99": round(p99, 2) if p99 is not None else None, "max": round(max(v), 2) if v else None}
        now = self.clock.now_ms()
        self.manquees.mettre_a_jour({mk: e.px for mk, e in self.reacteur.marches.items() if e.px}, now)
        try:   # PATCH 28 : rentabilité contrefactuelle des hausses non achetées (observation seule)
            self.manquees.contrefactuels(self.fournisseur_cf, now)
        except Exception:  # noqa: BLE001
            log.exception("contrefactuel des opportunités manquées impossible")
        dep = self.db.kv_get("nouveau_depart") or {}
        depart_ms = int(dep["ts_ms"]) if isinstance(dep, dict) and dep.get("ts_ms") else None
        self.db.kv_set("opportunites_manquees", {"ts": now, **self.manquees.resume(depart_ms)}, now)
        self.db.kv_set("opportunites_manquees_etat", self.manquees.etat(), now)
        self.db.kv_set("reactivite", {
            "ts": self.clock.now_ms(), "mode": self.reactivite, "transactions_recues": self.reacteur.transactions,
            "declenchements": self.reacteur.declenchements, "evaluations": self.evaluations_reactives,
            "en_attente": len(self._file_reactive),
            "latence_interne_ms": stats(self.lat_interne_ms), "duree_evaluation_ms": stats(self.lat_evaluation_ms),
            "latence_reseau_ms": stats(self.lat_reseau_ms), "latence_ordre_ms": stats(self.lat_ordre_ms),
            "etapes_ms": {k: stats(v) for k, v in self.lat_etapes_ms.items()},
            "objectifs": {"latence_interne_mediane_ms": 250, "latence_interne_p95_ms": 1000},
            "journal": list(self._journal_reactif)[-50:]}, self.clock.now_ms())

    async def boucle_reactive(self) -> None:  # pragma: no cover - boucle de production
        """Consommateur : réveillé à chaque marché signalé (au plus tard chaque seconde)."""
        self._reveil_reactif = asyncio.Event()
        dernier_pub = 0
        while True:
            try:
                await asyncio.wait_for(self._reveil_reactif.wait(), timeout=1.0)
            except TimeoutError:
                pass
            self._reveil_reactif.clear()
            try:
                await self.traiter_reactif()
                self.observer_decisions()
                if self.clock.now_ms() - dernier_pub >= 5000:
                    dernier_pub = self.clock.now_ms()
                    self.publier_reactivite()
            except Exception as e:  # noqa: BLE001
                log.warning("réactivité : passage ignoré", extra={"data": {"err": type(e).__name__}})

    def _journal_cadence(self, mode: str, now: int, entrees: list[dict[str, Any]], scanner: list[dict[str, Any]]) -> None:
        """PATCH 23 (refonte) — PREUVE de la cadence : à chaque cycle, minute de la décision, série utilisée (glissante
        ou horaire), signaux évalués, achats acceptés, avec répartition par minute de l'heure (0 à 59). Un moteur
        synchronisé sur l'heure pleine n'aurait de signaux nouveaux et d'achats qu'à la minute 0–2 ; ici chaque minute
        où une bougie 5 min se clôture peut porter une décision. Borné (200 dernières décisions détaillées)."""
        cle = f"journal_cadence_{mode}"
        j = self.db.kv_get(cle) or {}
        j.setdefault("debut_ms", now)
        minute = int(now // 60_000 % 60)
        par_min = j.setdefault("cycles_par_minute", [0] * 60)
        par_min[minute] += 1
        signaux = [e for e in entrees if e.get("strategy") not in (None, "-")]
        sig_min = j.setdefault("signaux_par_minute", [0] * 60)
        sig_min[minute] += len(signaux)
        ach_min = j.setdefault("achats_par_minute", [0] * 60)
        achats = [e for e in entrees if e.get("accepted")]
        ach_min[minute] += len(achats)
        series = [r.get("serie_decision") for r in scanner if r.get("serie_decision")]
        j["dernier_cycle"] = {"ts": now, "minute": minute, "cadence": self.cadence,
                              "marches_series_glissantes": series.count("glissante"),
                              "marches_series_horaires": series.count("horaire"),
                              "signaux": len(signaux), "achats": len(achats),
                              "requetes_5m_cumul": self.requetes_courtes, "erreurs_5m_cumul": self.erreurs_courtes}
        det = j.setdefault("decisions", [])
        for e in signaux:
            sr = e.get("serie") or {}
            det.append({"ts": now, "marche": e["market"], "strategie": e["strategy"], "action": e["action"],
                        "acceptee": bool(e.get("accepted")), "prix_achat": e.get("prix_achat"),
                        "serie": sr.get("serie"), "ancrage_ms": sr.get("ancrage_ms"), "repli": sr.get("repli"),
                        "horizons": sr.get("horizons"), "age_donnees_s": e.get("age_donnees_s"),
                        "duree_calcul_ms": sr.get("duree_calcul_ms"), "raisons": list(e.get("reasons") or [])[-3:]})
        j["decisions"] = det[-200:]
        self.db.kv_set(cle, j, now)

    # ------------------------------------------------------------ PATCH 15 : horizons intégrés (observation)
    def _obs(self) -> Any:
        from .portfolio.observation import ObservateurHorizons
        if getattr(self, "_obs_h", None) is None:
            self._obs_h = ObservateurHorizons(self.limits)
        return self._obs_h

    def _horizon_de(self, md: dict[str, Any], strategie: str) -> Any:
        obs = self._obs()
        k = md.get("cle_horizon")
        if k and k in obs.horizons and strategie in obs.horizons[k].strategies:
            return obs.horizons[k]
        return None

    async def observer_horizons(self) -> None:
        """Une fois par heure, après protections et décisions : chaîne en 12 étapes sur des marchés bornés,
        opportunités observées et leur issue, apprentissage durable. Achat seulement pour une stratégie AUTORISÉE
        (aucune par défaut) et en SIMULATION, par le pipeline normal (Guardian, plafonds, protection). Ne lève jamais."""
        try:
            now = self.clock.now_ms()
            obs = self._obs()
            if now // 3_600_000 == obs.derniere_heure:
                return
            marches = sorted(self.states, key=lambda m: -float(self.states[m].quote_volume_24h or 0))
            for mk, iv in obs.a_rafraichir(marches, now)[:4]:      # 4 requêtes publiques au plus par cycle
                try:
                    obs.mettre_en_cache(mk, iv, await self.rest.candles(mk, iv, limit=400), now)
                except Exception:  # noqa: BLE001 — donnée indisponible : l'étape « qualité » le dira
                    log.warning("observation : bougies indisponibles", extra={"data": {"market": mk, "iv": iv}})
            etat = dict(self.db.kv_get("observation_horizons", {}) or {})
            sp: dict[str, float | None] = {}
            for m, st in self.states.items():
                b = spread_bps(st.best_bid, st.best_ask)
                sp[m] = float(b) if b is not None else None
            vol = {m: float(st.quote_volume_24h) for m, st in self.states.items()}
            r = obs.observer(etat, marches, self.candles, sp, vol, now,
                             horloge_observation=self.clock.now_ms)
            if not r.get("execute"):
                return
            from .portfolio.observation import synthese
            etat["synthese"] = synthese(etat)
            etat["strategies_autorisees"] = sorted(obs.autorisees)
            self.db.kv_set("observation_horizons", etat, now)
            for prop in r.get("propositions", []):
                await self._entree_horizon(prop, now)
        except Exception:  # noqa: BLE001 — l'observation ne doit jamais gêner la gestion des positions
            log.exception("observation des horizons en échec")

    async def _entree_horizon(self, prop: dict[str, Any], now: int) -> None:
        """Achat d'une stratégie d'horizon AUTORISÉE : simulation seulement, une position par crypto dans le journal
        actuel (la seconde position d'horizon différent exige des sous-comptes : non activée), taille dans les plafonds
        existants, Guardian et protection habituels."""
        from .portfolio.decision import Proposal
        ex = self.exec
        c = prop.get("candidat") or {}
        mk = prop["marche"]
        if ex is None or ex.mode != "simulation" or self.guardian.state != State.SIMULATION:
            return
        st = self.states.get(mk)
        if st is None or mk in self.held_positions("simulation") or not c.get("stop"):
            return
        led = self._ledger("simulation")
        px = self.prices_eur()
        equity, cash = led.value_eur(px), led.s.cash.get("EUR", ZERO)
        expo = self._exposure("simulation", px) + ex.pending_buy_quote()
        montant = min(equity * self.limits.max_position_fraction, cash - equity * self.limits.min_reserve_fraction,
                      equity * self.limits.max_total_exposure_fraction - expo)
        montant = montant.quantize(D("0.01"), rounding="ROUND_DOWN") if montant > 0 else ZERO
        if montant < st.info.min_order_quote:
            return                                           # jamais arrondi vers le haut
        p = Proposal(mk, "acheter", c["strategie"], amount_quote=montant,
                     reasons=[f"chaîne de décision : {prop.get('conclusion')}"],
                     details={"stop": float(c["stop"]), "horizon": c.get("horizon"), "cle_horizon": c.get("cle_horizon"),
                              "methode": "chaîne 12 étapes (PATCH 15)", "esperance_nette": c.get("moyenne"),
                              "t_statistique": c.get("t"), "n_signaux_independants": c.get("n"),
                              "these": {"marche": mk, "strategie": c["strategie"], "horizon": c.get("horizon"),
                                        "prix_entree_vise": c.get("prix"), "esperance_nette": c.get("moyenne"),
                                        "scenario_defavorable": c.get("baisse_q10"), "scenario_favorable": c.get("hausse_q90"),
                                        "invalidation_prix": c.get("stop"), "n_cycles_passes": c.get("n"),
                                        "statut": "estimation non calibrée : cycles complets passés de la stratégie"}})
        chk = self._check(st, "buy", montant, True, equity, cash, expo + montant, "simulation")
        res = await ex.submit(OrderRequest(mk, "buy", "market", amount_quote=montant, strategy=p.strategy, check=chk,
                                           purpose="entree",
                                           stop_papier=D(str(c["stop"])) if self.precontrole_papier else None), cash)
        self._record_decision("simulation", p, res.accepted, p.reasons + res.reasons, False, res.intent_id)
        if res.accepted:
            meta = self._kv_get("position_meta_simulation", {}, "simulation")
            self._noter_entree(meta, mk, now, p, res.intent_id)
            self._kv_set("position_meta_simulation", meta, "simulation")
            self._archiver_ouverture("simulation", mk, now, p, res.intent_id)
            self._achats_du_cycle = getattr(self, "_achats_du_cycle", 0) + 1

    def _piliers(self, mk: str, df: pd.DataFrame, rt_cost: float) -> dict[str, Any]:
        """Trois piliers d'analyse (affichage seulement), recalculés une fois par nouvelle bougie. Ne lève jamais."""
        try:
            last = int(df.index[-1])
            hit = self._piliers_cache.get(mk)
            if hit is not None and hit[0] == last:
                return hit[1]
            from .analyse.piliers import analyser

            out = analyser(df, self.strategies, rt_cost, self._trades_by_market.get(mk))
            self._piliers_cache[mk] = (last, out)
            return out
        except Exception as e:  # noqa: BLE001 — une analyse d'affichage ne doit jamais gêner les décisions
            log.warning("piliers indisponibles", extra={"data": {"market": mk, "err": type(e).__name__}})
            return {"disponible": False, "raison": "analyse indisponible"}

    def _suivre_refus(self, now: int, entrees: list[dict[str, Any]]) -> None:
        """PATCH 23 — suivi EXPÉRIMENTAL des signaux refusés (observation seule : aucun effet sur les décisions)."""
        try:
            from .analyse import refus_suivi as RS

            etat = RS.migrer(self.db.kv_get("suivi_refus_simulation", None) or RS.nouvel_etat())
            from .analyse import contrefactuel as CF

            refuses = {e["market"] for e in entrees if e.get("strategy") not in (None, "-")
                       and not (e.get("action") == "acheter" and e.get("accepted"))}
            atr = {mk: CF.atr_1h(self.candles.get(mk)) for mk in refuses}
            RS.enregistrer(etat, now, entrees, float(self.fee_taker), atr)
            prix = {mk: float(st.best_bid) for mk, st in self.states.items() if st.best_bid}
            RS.observer(etat, now, prix)
            RS.contrefactuels(etat, self.fournisseur_cf, now)   # PATCH 28 : stop, sorties, coûts, bougies réelles
            etat["resume"] = RS.resume(etat)
            self.db.kv_set("suivi_refus_simulation", etat, now)
        except Exception:  # noqa: BLE001 — une observation en échec n'interrompt jamais le cycle
            log.exception("suivi des refus en échec")

    def cadence_mesuree(self) -> dict[str, Any]:
        """PATCH 28 : intervalle RÉEL entre les débuts de cycles de décision complets (60 derniers) : médiane,
        maximum, cycles en retard (> 2 min) et durée du dernier cycle. Sert à annoncer la prochaine analyse et à
        distinguer un simple décalage d'affichage d'un vrai retard du moteur."""
        d = list(self._debuts_decide)
        iv = sorted(b - a for a, b in zip(d, d[1:], strict=False))
        return {"n": len(iv), "intervalle_median_ms": iv[len(iv) // 2] if iv else None,
                "intervalle_max_ms": iv[-1] if iv else None,
                "cycles_en_retard": sum(1 for x in iv if x > 120_000),
                "duree_dernier_cycle_ms": getattr(self, "duree_decide_ms", None)}

    def _barres_5m(self, mk: str) -> Any:
        """PATCH 28 : bougies 5 min CLÔTURÉES réelles du marché (tampon du moteur, 120 h), ou None."""
        t = self.courts.get(mk)
        return t.df if t is not None and len(t.df) else None

    def _publish_explanation(self, mode: str, now: int, scanner: list[dict[str, Any]], entrees: list[dict[str, Any]],
                             equity: Decimal, px: dict[str, Decimal]) -> None:
        """Explication du cycle (backend/analyse/explication.py) + piliers détaillés, publiés pour l'API. Ne lève jamais."""
        self._noter_analyses(mode, now, len(scanner))
        try:
            from .analyse.explication import build
            from .portfolio import risque_auto as RA

            prof = P.get(P.DEFAULT)
            k_min = RA.K_MIN if mode == "simulation" else float(prof.incertitude_k)
            exp = build(now_ms=now, mode=mode, etat=self.guardian.state.value, profil={
                        "nom": RA.NOM if mode == "simulation" else prof.nom,
                        "libelle": RA.LIBELLE if mode == "simulation" else prof.libelle,
                        "portee": "simulation" if mode == "simulation" else "réel : paramètres d'origine"},
                        scanner=scanner, entrees=entrees,
                        sorties=self._exits.get(mode, []), equity=float(equity),
                        exposition=float(self._exposure(mode, px)), n_positions=len(self.held_positions(mode)),
                        filtres=sorted(self.db.kv_get("filtres_actifs_simulation", []) or []) if mode == "simulation"
                        else [], decision_every_ms=60_000, suspendu=self.writes_suspended,
                        cadence_mesuree=self.cadence_mesuree(),
                        cadence=self.cadence, pas_ms=GL.PAS_MS)
            # PATCH 23 : seuil statistique EFFECTIF = max(k du profil, seuil corrigé des tests multiples). Le k du profil
            # (1 en agressif) ne l'abaisse jamais : avec des centaines de marchés, c'est le seuil corrigé qui s'applique.
            from .strategies.cycle import seuil_tests_multiples
            n_hyp = max(1, len(self.decider.strategies) * len(self.states))
            corrige = float(seuil_tests_multiples(n_hyp))
            exp["seuil_statistique"] = {
                "k_profil": k_min, "seuil_corrige": round(corrige, 3),
                "effectif": round(max(k_min, corrige), 3), "hypotheses": n_hyp,
                "strategies": len(self.decider.strategies), "marches_surveilles": len(self.states),
                "note": "seuil t effectif = max(2, seuil corrigé des tests multiples sur stratégies × marchés "
                        "surveillés, α = 10 %) ; la gestion automatique du risque règle la taille, jamais l'exigence "
                        "statistique"}
            self.db.kv_set("robot_explication", exp, now)
            if mode == "simulation":
                self._suivre_refus(now, entrees)
            keep = {r["market"] for r in scanner}
            self.db.kv_set("piliers", {"ts": now, "marches": {m: v[1] for m, v in self._piliers_cache.items()
                                                               if m in keep}}, now)
        except Exception as e:  # noqa: BLE001
            if is_disk_full_error(e):
                self.on_disk_full(e)
            else:
                log.warning("explication des décisions indisponible", extra={"data": {"err": type(e).__name__}})

    def _exposure(self, mode: str, px: dict[str, Decimal]) -> Decimal:
        """Valeur des positions DÉTENUES (journal des fills), hors ordres en attente. Position sans prix actuel
        (marché suspendu, absent du ticker) : dernier prix connu, sinon coût moyen — jamais 0 (D5)."""
        total = ZERO
        for h in self.held_positions(mode).values():
            base = h.market.split("-")[0]
            total += h.qty * (px.get(base) or self._last_px.get(base) or h.avg_cost)
        return total

    def _consider_reallocation(self, mode: str, p: Any, held: dict[str, HeldPosition]) -> None:
        """Opportunité bloquée faute de liquidités : libérer la position la plus faible si le gain net
        (après frais de changement, hystérésis et incertitude) est positif. La vente se fait au cycle suivant
        par manage_positions (stop natif annulé et confirmé d'abord)."""
        from .portfolio.actions import ActionEstimate, pick_reallocation
        from .portfolio.decision import nets_cycle
        from .strategies.cycle import Regles

        n = int(p.details.get("n_signaux_independants") or 0)
        if n < 20 or self.guardian.state not in (State.SIMULATION, State.REAL):
            return  # en pause/incident : vendre sans pouvoir racheter serait une rotation nuisible
        cand = ActionEstimate(p.market, float(p.details.get("esperance_nette", 0.0)),
                              float(p.details.get("ecart_type", 1.0)) / max(1, n) ** 0.5, n)
        ests = {}
        for mk, h in held.items():
            strat = next((s for s in self.strategies if s.name == h.strategy), None)
            df = self.candles.get(mk)
            if strat is None or df is None:
                continue
            sig = strat.signals(df)
            # PATCH 15 (contre-expertise) : même estimation que l'entrée — cycles complets, coûts déduits (avant : sortie
            # fictive à 24 h et frais seuls, incomparable avec l'espérance du candidat)
            r = nets_cycle(df, sig, Regles(frais=float(self.fee_taker)))
            if len(r) >= 20:
                ests[mk] = ActionEstimate(mk, float(r.mean()), float(r.std(ddof=1) / len(r) ** 0.5), len(r))
        # coût du changement : vente ANTICIPÉE de la position libérée (frais preneur + demi-écart + glissement) et
        # rachat à venir de la position libérée si sa thèse reste valable — soit un aller-retour complet en plus
        rt = Regles(frais=float(self.fee_taker))
        victim, gain = pick_reallocation(ests, cand, switch_cost=2 * (rt.frais + rt.demi_ecart + rt.glissement))
        if victim:
            self._realloc[mode][victim] = {"au_profit_de": p.market, "gain_borne_basse": gain.borne_basse if gain else None,
                                           "ts": self.clock.now_ms()}
            self.db.kv_set(f"realloc_{mode}_affichage", self._realloc[mode], self.clock.now_ms())

    def _check(self, st: MarketState, side: str, amount_q: Decimal, entry: bool, equity: Decimal, cash: Decimal,
               exposure_after: Decimal, mode: str) -> IntentCheck:
        held = self.held_positions(mode).get(st.info.market)
        pos_after = (held.qty * (st.best_bid or ZERO) if held else ZERO) + (amount_q if entry else ZERO)
        return IntentCheck(st.info.market, side, "market", amount_q, entry, not entry,
                           data_age_ms=data_age_ms(st, self.clock.now_ms(), self.clock_skew_ms), market_trading=st.info.is_trading,
                           spread_bps=spread_bps(st.best_bid, st.best_ask), anomaly=st.anomaly_score,
                           min_order_quote=st.info.min_order_quote, available_quote=cash, equity=equity,
                           exposure_after=exposure_after, position_after=pos_after, mode=mode)

    async def _protective_exit(self, ex: ExecutionEngine, mk: str, st: MarketState, strategy: str, purpose: str,
                               equity: Decimal, cash: Decimal, stop: Decimal, *,
                               traces_papier: list[SubmitResult] | None = None) -> tuple[str, bool, list[str]]:
        """Vente de protection au marché SANS jamais laisser la position nue (contre-expertise phase 6, D1) :
        1. la vente est évaluée par le Guardian AVANT d'annuler le stop hébergé : refusée => stop conservé ;
        2. le stop est annulé (annulation confirmée), puis la vente est soumise ;
        3. vente refusée ou en échec après l'annulation => stop REPOSÉ immédiatement et notification."""
        mode = ex.mode
        h = self.held_positions(mode).get(mk)
        if h is None:
            return "DEJA_VENDUE", False, ["position déjà soldée"]
        # PATCH 13 : après une sortie refusée APRÈS l'annulation du stop, aucune nouvelle tentative avant le délai de garde
        # (sinon : annulation / repose du stop à chaque cycle, fenêtres sans protection répétées)
        bloque = self._sorties_refusees.get((mode, mk), 0)
        if self.clock.now_ms() - bloque < SORTIE_REFUSEE_GARDE_MS:
            return "EN_ATTENTE", False, ["vente refusée récemment : nouvelle tentative après le délai de garde (stop conservé)"]
        qty = st.info.round_amount(h.qty)

        def check() -> IntentCheck:
            c = self._check(st, "sell", qty * (st.best_bid or ZERO), False, equity, cash, ZERO, mode)
            c.order_type = "market"
            c.order_type_supported = st.info.supports("market")
            c.min_order_base = st.info.min_order_base
            c.sell_amount_base = qty
            return c
        pre = self.guardian.check(check())
        if not pre.allowed:
            return "NON_TENTEE", False, ["sortie refusée AVANT annulation du stop (stop conservé)", *pre.reasons]
        ok, why = await self.protect[mode].release_for_exit(mk)
        if not ok:
            return "REPORTEE", False, [why]
        h2 = self.held_positions(mode).get(mk)
        if h2 is None:
            return "DEJA_VENDUE", False, ["le stop a été exécuté pendant l'annulation"]
        qty = st.info.round_amount(h2.qty)
        try:
            r = await ex.submit(OrderRequest(mk, "sell", "market", amount=qty, strategy=strategy, is_entry=False,
                                             is_protective=True, position_qty=h2.qty, purpose=purpose,
                                             ref_price=st.best_bid, check=check()), cash)
        except Exception as e:  # noqa: BLE001 — P1 : vente en échec réseau APRÈS l'annulation du stop
            # (intention restée SUBMITTING/UNKNOWN : reprise par `recover` au cycle suivant, jamais resoumise)
            r = SubmitResult("", "ERREUR", False, [f"vente en échec ({type(e).__name__}) : {str(e)[:150]}"])
        if traces_papier is not None and mode == "simulation":
            traces_papier.append(r)
        if r.intent_id:  # PATCH 16 : lien décision → intention pour les ventes (relu par l'appelant)
            self._derniere_intention_sortie[(mode, mk)] = r.intent_id
        if r.accepted:
            return r.status, True, r.reasons
        h3 = self.held_positions(mode).get(mk)
        reasons = list(r.reasons)
        if h3 is not None:
            self._sorties_refusees[(mode, mk)] = self.clock.now_ms()
            # notifiée AVANT la repose (qui peut elle-même échouer) : la position est nue à cet instant
            self.notifier.notify("arret_protection", f"Sortie {mode} {mk} refusée après annulation du stop : "
                                 f"{'; '.join(r.reasons)[:200]}", dedup_key=f"sortie-{mode}-{mk}")
            if stop > 0:
                ps = await self.protect[mode].ensure(mk, h3.qty, stop, st.best_bid)
                reasons.append(f"stop reposé : {ps.state}" if ps.protected else f"stop NON reposé : {ps.reason}")
        return r.status, False, reasons

    # ------------------------------------------------------------ liquidation manuelle
    def _liq_mode(self) -> str:
        """La liquidation vise le réel dès qu'un exécuteur réel existe et détient des positions."""
        if self.real_exec is not None and self.held_positions("real"):
            return "real"
        return "simulation"

    def liquidation_estimate(self) -> dict[str, Any]:
        mode = self._liq_mode()
        out: list[dict[str, Any]] = []
        total = ZERO
        for mk, h in self.held_positions(mode).items():
            st = self.states.get(mk)
            bid = st.best_bid if st else None
            if bid is None or st is None:
                out.append({"market": mk, "qty": fmt(h.qty), "estimation": None, "note": "prix indisponible"})
                continue
            got_b, got_q, full = (self.paper.books[mk].estimate_fill("sell", amount_base=h.qty)
                                  if self.paper and mk in self.paper.books else (h.qty, h.qty * bid, False))
            gross = got_q if full else h.qty * bid
            fee = gross * self.fee_taker
            dust = gross < st.info.min_order_quote
            out.append({"market": mk, "qty": fmt(h.qty), "brut_eur": fmt(gross), "frais_eur": fmt(fee),
                        "net_eur": fmt(gross - fee), "poussiere_invendable": dust,
                        "profondeur_suffisante_au_meilleur_prix": full})
            if not dust:
                total += gross - fee
        est = {"id": new_id(), "ts": self.clock.now_ms(), "mode": mode, "lignes": out, "net_total_eur": fmt(total),
               "avertissement": "Estimation sur le carnet connu ; le glissement réel peut être supérieur."}
        self._liq_estimate = est  # référence : mémoire du moteur (la base n'en a qu'une copie d'affichage)
        self.db.kv_set("liquidation_estimate", est, self.clock.now_ms())
        return est

    async def liquidate(self, payload: dict[str, Any]) -> dict[str, Any]:
        est = self._liq_estimate
        if not est or est["id"] != payload.get("estimate_id") or self.clock.now_ms() - est["ts"] > 120_000:
            return {"ok": False, "reasons": ["estimation absente, déjà utilisée ou expirée (2 min) : recommencer"]}
        if est.get("mode") == "real" or self.command_key is not None:
            why = self._verify_signed("liquidation_confirm", payload)
            signed = payload.get("sig_fields") or {}
            if why or signed.get("estimate_id") != est["id"] or signed.get("confirmation") != "LIQUIDER" or (
                    "mode" in signed and signed.get("mode") != est["mode"]):
                return {"ok": False, "reasons": [why or "champs signés incohérents"]}
        elif not payload.get("password_ok") or payload.get("confirmation") != "LIQUIDER":
            return {"ok": False, "reasons": ["confirmation invalide"]}
        self._liq_estimate = None  # usage unique
        self.db.kv_set("liquidation_estimate", None, self.clock.now_ms())
        await self.refresh_tickers()  # jamais de vente sur des prix périmés
        mode = est["mode"]
        ex = self.real_exec if mode == "real" else self.paper_exec
        assert ex is not None
        results = []
        for mk in self.held_positions(mode):
            st = self.states.get(mk)
            if st is None:
                continue
            h = self.held_positions(mode).get(mk)
            status, _, reasons = await self._protective_exit(ex, mk, st, "liquidation_manuelle", "liquidation",
                                                             ZERO, ZERO, h.stop if h else ZERO)
            results.append({"market": mk, "status": status, "reasons": reasons})
        return {"ok": True, "mode": mode, "resultats": results}

    # ------------------------------------------------------------ notifications de transactions
    def notify_transactions(self) -> None:
        """Achat / vente EXÉCUTÉS (table fills) -> notification (backend/notify/transactions.py). Lecture seule des
        exécutions et de la comptabilité ; seuls deux curseurs de notification sont écrits (table kv). Toute erreur
        est journalisée et avalée : le moteur, les ordres et les protections n'en dépendent jamais."""
        if self.writes_suspended:  # disque plein : reprise au cycle suivant, rien n'est perdu (curseur inchangé)
            return
        try:
            for n in collect_trade_notices(self.db, self.capital_initial(), self.clock.now_ms()):
                self.notifier.notify_trade(n)
        except Exception as e:  # noqa: BLE001
            log.warning("notifications de transactions indisponibles", extra={"data": {"err": type(e).__name__}})

    # ------------------------------------------------------------ snapshot / santé
    def snapshot(self, force: bool = False) -> None:
        now = self.clock.now_ms()
        if (force or now - self.last_snapshot_ms >= 60_000) and not self.writes_suspended:  # 1/min
            px = self.prices_eur()
            for ex in self.execs():
                led = self._ledger(ex.mode)
                v = led.value_eur(px)
                cash = led.s.cash.get("EUR", ZERO)
                self.db.exec("INSERT OR REPLACE INTO equity_snapshots VALUES(?,?,?,?,?)",
                             (now, ex.mode, fmt(v), fmt(cash), fmt(v - cash)))
            self.last_snapshot_ms = now
        self.update_bilan()
        self.update_bilan_quotidien()
        self.heartbeat(data_ok=self.donnees_fraiches(now))

    def _ws_summary(self) -> dict[str, Any] | None:
        if self.ws_feed is None:
            return None
        try:
            return self.ws_feed.summary(self.clock.now_ms())
        except Exception:  # noqa: BLE001
            return {"erreur": "résumé indisponible"}

    def heartbeat(self, data_ok: bool) -> None:
        """Signe de vie du moteur, distinct de la fraîcheur des données de marché."""
        self._last_hb_ms = self.clock.now_ms()
        ex = self.exec
        mode = ex.mode if ex else "simulation"
        reelles = 0
        if self.real_exec is not None:
            try:  # D1 : exposition RÉELLE encore gérée même si les nouvelles entrées passent par la simulation
                reelles = len(self.held_positions("real"))
            except Exception:  # noqa: BLE001
                reelles = -1  # inconnu : l'affichage doit prendre la prudence (RÉEL)
        frozen = self.loop_frozen()
        self.db.kv_set("engine_heartbeat", {"ts": self.clock.now_ms(), "mode": mode, "pid": os.getpid(),
                                            "n_markets": len(self.markets), "data_ok": data_ok,
                                            "last_data_ms": self.last_data_ms,
                                            # PATCH 17 : trois états distincts (moteur vivant / flux / données fraîches)
                                            "carnets_en_echec": self._echec_carnets, "flux_fige": self.feed_frozen,
                                            "max_stale_ms": self.limits.max_stale_ms,
                                            "derniere_erreur": self.derniere_erreur,
                                            "erreurs_bougies": self.erreurs_bougies,
                                            # PATCH 18 (P0) : preuve que la décision tourne + erreurs isolées
                                            "cycles_decision": self.cycles_decision,
                                            "dernier_decide_ms": self.dernier_decide_ms,
                                            "duree_decide_ms": self.duree_decide_ms,
                                            "erreurs_isolees": {"positions": sorted(self.erreurs_isolees["positions"]),
                                                                "analyse": sorted(self.erreurs_isolees["analyse"])},
                                            "real_exec": self.real_exec is not None,
                                            "positions_reelles_ouvertes": reelles,
                                            "last_cycle_ms": self.last_cycle_ms, "boucle_figee": frozen,
                                            "flux_ws": self._ws_summary(),
                                            "disque": {"niveau": self.disk_level, "libre_mo": self.disk_free_mb,
                                                       "ecritures_suspendues": self.writes_suspended}},
                         self.clock.now_ms())
        self.publish_display()  # l'API ne voit que cette copie (affichage.db, montée :ro dans l'API)

    def vigil_once(self) -> None:
        """Vigie (phase 7, tâche asyncio parallèle à la boucle) : si la boucle est bloquée dans un appel réseau
        (Bitvavo sans réponse : 5 tentatives × 10 s par requête, soit plus de 2 min par cycle — mesuré), le drapeau
        d'arrêt d'urgence SSH est quand même appliqué et le battement de cœur continue (sinon l'API et le contrôle
        de santé déclaraient le moteur mort). Synchrone : jamais entrelacé au milieu d'une transaction. Ne lève jamais."""
        now = self.clock.now_ms()
        try:
            self._check_emergency_file()
        except Exception:  # noqa: BLE001
            log.exception("vigie : drapeau d'arrêt d'urgence non lu")
        if self.loop_frozen():
            self.notifier.notify("panne_prolongee", "Boucle du moteur figée depuis plus de 10 min : aucune décision ni "
                                 "audit des protections. Redémarrer le moteur (docs/RUNBOOKS.md).",
                                 dedup_key=f"boucle-figee-{self.last_cycle_ms}")
            if (self.on_frozen is not None and not self._frozen_exit_done
                    and now - self.last_cycle_ms > self.frozen_exit_after_ms):
                self._frozen_exit_done = True
                log.error("boucle figée : sortie du processus pour redémarrage automatique",
                          extra={"data": {"dernier_cycle_ms": self.last_cycle_ms}})
                try:
                    self.notifier.notify("panne_prolongee", "Boucle figée depuis plus de 15 min : redémarrage "
                                         "automatique du moteur.", dedup_key=f"boucle-redemarrage-{self.last_cycle_ms}")
                    flush = getattr(self.notifier, "flush", None)
                    if flush:
                        flush(10.0)
                finally:
                    self.on_frozen()
        if now - self._last_hb_ms < 10_000:
            return
        try:
            self.heartbeat(data_ok=self.donnees_fraiches(now))
        except Exception as e:  # noqa: BLE001
            if is_disk_full_error(e):
                self.on_disk_full(e)
            else:
                log.exception("vigie : battement de cœur non écrit")

    def update_bilan(self, force: bool = False) -> None:
        """Bilan financier de la simulation et cycle d'apprentissage EN OMBRE (phase 8), une fois par heure, en
        lecture seule du journal (backend/learning) ; publié dans la copie d'affichage (clé « bilan_simulation »).
        Rien n'est appliqué au compte simulé. Suspendu en disque critique. Ne lève jamais."""
        now = self.clock.now_ms()
        if self.writes_suspended or (not force and now - self._last_bilan_ms < 3_600_000):
            return
        self._last_bilan_ms = now
        try:
            from .learning import apprentissage as A
            from .learning.bilan import bilan, round_trips
            from .research.registry import Registry

            trades = round_trips(self.db, "simulation")
            from .analyse.retour import analyse as retour_experience
            from .learning.bilan import trades_as_dicts

            by_m: dict[str, list[dict[str, Any]]] = {}
            for t in trades_as_dicts(trades):
                by_m.setdefault(t["market"], []).append(t)
            self._trades_by_market = by_m
            self._piliers_cache.clear()  # l'historique propre de chaque crypto inclut ces transactions
            self.db.kv_set("retour_experience", {"genere_ms": now, **retour_experience(self.db, trades)}, now)
            try:  # PATCH 27 : analyse d'apprentissage des positions clôturées (observation)
                from .analyse.apprentissage_trades import analyser as apprentissage_trades

                self.db.kv_set("apprentissage_transactions",
                               {"genere_ms": now, **apprentissage_trades(trades, self.candles)}, now)
            except Exception:  # noqa: BLE001 — information seulement
                log.exception("analyse d'apprentissage des transactions impossible")
            stored = self.db.kv_get("apprentissage_propositions", [])
            policies, judged = A.cycle(trades, stored, Registry(self.db, self.clock.now_ms, role="lab"),
                                       float(self.capital_initial()), now)
            if len(policies) != len(stored):
                self.db.kv_set("apprentissage_propositions", policies, now)
            self.db.kv_set("bilan_simulation", {
                "genere_ms": now, "bilan": bilan(self.db, self.capital_initial(), self.s.monthly_hosting_eur, now,
                                                 flows=self._sim_flows()),
                "apprentissage": {"propositions": judged[-5:],
                                  "note": "en ombre : jamais appliqué au compte simulé ; activation par le propriétaire"},
            }, now)
        except Exception as e:  # noqa: BLE001 — un bilan impossible ne doit jamais gêner la simulation
            if is_disk_full_error(e):
                self.on_disk_full(e)
            else:
                log.exception("bilan de la simulation impossible")

    def update_bilan_quotidien(self, force: bool = False) -> None:
        """PATCH 30 — bilan QUOTIDIEN (journée Europe/Paris) de la simulation : provisoire toutes les 5 min (clé
        ``bilan_quotidien_provisoire_simulation``), FINAL une fois la journée close (table ``bilans_quotidiens``,
        jamais réécrite ni effacée). Seules les journées postérieures à la mise en service du bilan sont finalisées :
        aucun bilan n'est reconstitué pour des journées dont le suivi n'a jamais été enregistré. Ne lève jamais."""
        now = self.clock.now_ms()
        if self.writes_suspended or (not force and now - getattr(self, "_last_bilan_q_ms", -10**15) < 300_000):
            return
        self._last_bilan_q_ms = now
        try:
            from .bilan import quotidien as BQ
            mode = "simulation"
            aujourd_hui = BQ.jour_de(now)
            depuis = self.db.kv_get("bilan_quotidien_depuis")
            if not depuis:
                depuis = aujourd_hui
                self.db.kv_set("bilan_quotidien_depuis", depuis, now)
            px = {mk: float(v) for mk, v in self._prix_marches().items()}
            led = self._ledger(mode)
            eq = float(led.value_eur(self.prices_eur()))
            cap = float(self.capital_initial())
            # journées closes non encore finalisées (au plus 7 en arrière, jamais avant la mise en service)
            from datetime import date, timedelta
            j = date.fromisoformat(aujourd_hui) - timedelta(days=1)
            for _ in range(7):
                if j.isoformat() < depuis:
                    break
                jj = j.isoformat()
                if self.db.one("SELECT 1 FROM bilans_quotidiens WHERE jour=? AND mode=?", (jj, mode)) is None:
                    b = BQ.calculer(self.db, mode, jj, now, capital_defaut=cap)
                    self.db.exec("INSERT OR IGNORE INTO bilans_quotidiens(jour,mode,statut,ts,version,resume,contenu) "
                                 "VALUES(?,?,?,?,?,?,?)", (jj, mode, "final", now, BQ.VERSION,
                                                          json.dumps(_resume_bilan(b), ensure_ascii=False),
                                                          json.dumps(b, ensure_ascii=False, default=str)))
                j -= timedelta(days=1)
            b = BQ.calculer(self.db, mode, aujourd_hui, now, equity_actuelle=eq, prix=px, capital_defaut=cap)
            self.db.kv_set(f"bilan_quotidien_provisoire_{mode}", b, now)
        except Exception as e:  # noqa: BLE001 — un bilan impossible ne doit jamais gêner la simulation
            if is_disk_full_error(e):
                self.on_disk_full(e)
            else:
                log.exception("bilan quotidien impossible")

    def _prix_marches(self) -> dict[str, Decimal]:
        """Prix vendables (meilleure offre d'achat, sinon dernier prix) des marchés connus, pour valoriser le latent."""
        out: dict[str, Decimal] = {}
        for mk, st in self.states.items():
            p = st.best_bid or st.last_price
            if p is not None and p > 0:
                out[mk] = p
        return out

    def _noter_analyses(self, mode: str, now: int, n: int) -> None:
        """PATCH 30 : nombre maximal de marchés analysés dans la journée (Europe/Paris), pour le bilan quotidien."""
        try:
            from .bilan.quotidien import jour_de
            j = jour_de(now)
            a = dict(self.db.kv_get(f"analyses_quotidiennes_{mode}", {}) or {})
            if n > int((a.get(j) or {}).get("marches") or 0):
                a[j] = {"marches": int(n)}
                self.db.kv_set(f"analyses_quotidiennes_{mode}", dict(sorted(a.items())[-60:]), now)
        except Exception:  # noqa: BLE001 — compteur d'affichage seulement
            log.warning("compteur des analyses quotidiennes non enregistré", exc_info=True)

    def _archiver_suivi(self, mode: str, mk: str, md: dict[str, Any] | None) -> None:
        """PATCH 30 : conserve le suivi de sécurisation (plus haut, baisse maximale, évolution de la protection) d'une
        position soldée, pour le bilan quotidien et l'analyse des décisions. Borné (500 positions)."""
        if not md or not md.get("securisation"):
            return
        try:
            rec = {"marche": mk, "entry_ts": md.get("entry_ts"), "intent_achat": md.get("intent_id"),
                   "strategie": md.get("strategy"), "clos_ms": self.clock.now_ms(), **md["securisation"]}
            arch = list(self.db.kv_get(f"suivis_securisation_{mode}", []) or [])
            self.db.kv_set(f"suivis_securisation_{mode}", (arch + [rec])[-500:], self.clock.now_ms())
        except Exception:  # noqa: BLE001 — archive d'affichage seulement
            log.warning("suivi de sécurisation non archivé", exc_info=True)

    def update_ws_markets(self, force: bool = False) -> None:
        """Marchés suivis par le WebSocket : positions détenues d'abord, puis les marchés EUR les plus liquides."""
        if self.ws_feed is None:
            return
        now = self.clock.now_ms()
        if not force and now - self._last_ws_markets_ms < 600_000:
            # V2026.12 : une position NOUVELLE (achat du cycle) est suivie à la seconde sans attendre 10 min
            try:
                nouvelles = set(self.held_positions("simulation")) - set(self.ws_feed.markets)
                if self.real_exec is not None:
                    nouvelles |= set(self.held_positions("real")) - set(self.ws_feed.markets)
            except Exception:  # noqa: BLE001
                nouvelles = set()
            if not nouvelles:
                return
        self._last_ws_markets_ms = now
        held: list[str] = []
        for mode in ("real", "simulation"):
            if mode == "real" and self.real_exec is None:
                continue
            try:
                held += list(self.held_positions(mode))
            except Exception:  # noqa: BLE001 — journal illisible : la sélection se rabat sur les marchés liquides
                log.warning("positions illisibles pour la sélection du WebSocket", extra={"data": {"mode": mode}})
        sel = (self.adaptatif.marches if self.adaptatif is not None else {})

        def interet(m: str) -> tuple[float, float]:  # PATCH 14 final : marchés établis les plus intéressants d'abord
            sc = (sel.get(m) or {}).get("score_selection")
            return (sc if sc is not None else -1e9, float(self.states[m].quote_volume_24h or 0))
        liquid = sorted((m for m, st in self.states.items() if st.info.quote == self.s.quote_currency
                         and st.info.is_trading), key=interet, reverse=True)
        surv = [m for m in (self.evenementiel.surveillance if self.evenementiel is not None else {}) if m not in held]
        if self.sorties_dynamiques is not None:  # surveillance renforcée après une vente (réinvestissement observé)
            surv += [m for m in self.sorties_dynamiques.marches_surveillance() if m not in held and m not in surv]
        if self.ws_feed.set_markets(held + surv + [m for m in liquid if m not in held and m not in surv]):
            log.info("marchés suivis par le WebSocket", extra={"data": {"n": len(self.ws_feed.markets)}})

    def check_ws_feed(self) -> None:
        """Alerte unique si le flux WebSocket est coupé au-delà de `ws_alert_after_ms` (repli sur les règles REST)."""
        if self.ws_feed is None or not self.ws_feed.markets:
            return
        now = self.clock.now_ms()
        if self.ws_feed.feed_alive(now):
            if self._ws_down_since_ms:
                log.warning("flux WebSocket rétabli")
            self._ws_down_since_ms = 0
            return
        if not self._ws_down_since_ms:
            self._ws_down_since_ms = now
        elif now - self._ws_down_since_ms > self.ws_alert_after_ms:
            self.notifier.notify("incident", "Flux WebSocket Bitvavo coupé depuis plus d'une minute : horodatage de "
                                 "l'échange indisponible, repli sur les contrôles REST.",
                                 dedup_key=f"ws-coupe-{self._ws_down_since_ms}")

    def loop_frozen(self) -> bool:
        """Aucun cycle de boucle terminé depuis `frozen_after_ms` (D3) ; faux avant le premier cycle."""
        return self.last_cycle_ms > 0 and self.clock.now_ms() - self.last_cycle_ms > self.frozen_after_ms

    # ------------------------------------------------------------ V2026.12 : réveil immédiat de la boucle principale
    def reveiller(self) -> None:
        """Demande un cycle immédiat (stop franchi détecté par l'analyse à la seconde). Sans effet hors boucle."""
        ev = getattr(self, "_reveil", None)
        if ev is not None:
            ev.set()
        self.reveils = getattr(self, "reveils", 0) + 1

    async def attendre_cycle(self, max_s: float = 5.0) -> bool:
        """Attend la fin de l'intervalle normal (5 s) OU un réveil. Retourne True si un réveil a écourté l'attente."""
        ev = getattr(self, "_reveil", None)
        if ev is None:
            ev = self._reveil = asyncio.Event()
        try:
            await asyncio.wait_for(ev.wait(), timeout=max_s)
            return True
        except TimeoutError:
            return False
        finally:
            ev.clear()

    async def vigil(self, every_s: float = 5.0) -> None:  # pragma: no cover - boucle de production
        while True:
            await asyncio.sleep(every_s)
            self.vigil_once()

    async def idle_tick(self) -> None:
        """Attente après une erreur de boucle (échange injoignable, données refusées…) : l'arrêt d'urgence SSH et les
        commandes restent traités, et le battement de cœur continue (phase 7 : sans lui, une panne prolongée de
        Bitvavo faisait passer le moteur pour mort jusqu'à 65 s). Ne lève jamais."""
        try:
            self._check_emergency_file()
        except Exception:  # noqa: BLE001
            log.exception("drapeau d'arrêt d'urgence non lu")
        try:
            await self.process_commands()
        except Exception:  # noqa: BLE001
            log.exception("commandes non traitées")
        try:
            # PATCH 17 : avant, TOUTE erreur de boucle (même une erreur de calcul, prix bien reçus) publiait
            # « données périmées ». La fraîcheur réelle est publiée ; l'erreur l'est à part (`derniere_erreur`).
            self.heartbeat(data_ok=self.donnees_fraiches())
        except Exception as e:  # noqa: BLE001
            if is_disk_full_error(e):
                self.on_disk_full(e)
            else:
                log.exception("battement de cœur non écrit")

    async def step(self) -> None:
        try:
            await self._step()
            self.derniere_erreur = None
        except Exception as e:
            # PATCH 17 : publiée dans le battement de cœur (type seulement : jamais de message pouvant contenir un secret)
            self.derniere_erreur = {"type": type(e).__name__, "ms": self.clock.now_ms()}
            raise
        finally:
            self._audit_protections()  # invariant de protection, même si le cycle échoue (P1, P4)
            self.notify_transactions()  # transactions EXÉCUTÉES seulement ; jamais d'exception
            self.last_cycle_ms = self.clock.now_ms()  # cycle terminé (même en erreur) : la boucle n'est pas figée

    async def _step(self) -> None:
        now = self.clock.now_ms()
        self.check_disk()  # phase 7 : avant toute écriture du cycle
        # Arrêt d'urgence par SSH : fichier déposé dans le répertoire d'état du MOTEUR (l'API ne peut ni le
        # créer ni le neutraliser, contrairement à une ligne de control_commands)
        self._check_emergency_file()
        # Les commandes de contrôle (arrêt d'urgence, pause) passent AVANT tout accès réseau. Un échec du canal
        # (API compromise) ne doit JAMAIS empêcher la gestion des positions et des protections.
        await self._safe_commands()
        if not self.guardian.verify_integrity():
            self.notifier.notify("securite", "Falsification de l'état du Guardian détectée : INCIDENT")
        if now - self.last_clock_sync_ms >= CLOCK_SYNC_EVERY_MS:
            await self.measure_clock_skew()
        try:
            if now - self.last_markets_ms > 600_000:
                await self.refresh_markets()
            await self.refresh_tickers()
        except Exception:
            self._echec_carnets = True
            self.heartbeat(data_ok=False)
            raise
        self.update_ws_markets()
        self.check_ws_feed()
        await self._safe_commands()
        self.publish_live_prices()  # PATCH 10 : cours en direct des positions (affichage)
        await self.executer_evenementiel()  # PATCH 14 : ordres de la stratégie événementielle (mode simulation seulement)
        if self.real_exec is not None and not self._open_orders_checked:
            try:  # premier cycle après démarrage : ordres ouverts chez l'échange vs journal (D7)
                await self.check_open_orders(self.real_exec)
                self._open_orders_checked = True
            except Exception as e:  # noqa: BLE001
                log.warning("rapprochement des ordres ouverts impossible", extra={"data": {"err": repr(e)[:200]}})
        if now - self.last_purge_ms >= PURGE_EVERY_MS and not self.writes_suspended:
            self.purge_history()
        for ex in self.execs():
            await ex.recover()
            await ex.refresh_open()
            await ex.cancel_stale_entries(ENTRY_LIMIT_TTL_MS)
        if getattr(self, "_remplis_hors_cycle", False) and self.exec is not None and self.exec.mode == "simulation":
            # PATCH 6 : un ordre limité (ou une partie) vient d'être exécuté (et relu dans le journal) entre deux cycles de décision : la
            # position est protégée (ou signalée non protégeable) IMMÉDIATEMENT, sans attendre jusqu'à 60 s
            self._remplis_hors_cycle = False
            async with self._verrou_decision:
                await self.manage_positions(self.exec)
        if self.real_exec is not None and now - self.last_fee_refresh_ms > 3_600_000:
            await self.refresh_fees()
        if now - self.last_decision_ms >= 60_000 and self.writes_suspended:
            # disque presque plein : positions et protections seulement (aucune décision, aucune entrée)
            held_s = sorted(set(self.held_positions("simulation")) | (set(self.held_positions("real"))
                                                                      if self.real_exec is not None else set()))
            stale_h = [m for m in held_s if m not in self.candles or int(self.candles[m].index[-1]) + 2 * INTERVAL_MS <= now]
            if stale_h:
                await self.refresh_candles(stale_h[:20])
            for ex in self.execs():
                await self.manage_positions(ex)
            self.last_decision_ms = now
        elif now - self.last_decision_ms >= 60_000:
            eligible = [m for m, st in self.states.items()
                        if check_eligibility(st, self.limits, now, clock_skew_ms=self.clock_skew_ms).eligible]
            held = set(self.held_positions("simulation"))
            if self.real_exec is not None:
                held |= set(self.held_positions("real"))
            # PATCH 16 (P0) : positions détenues d'abord, puis marchés éligibles par volume décroissant (avant : ordre
            # alphabétique de la cote, et 20 marchés au plus par cycle -> la fin de l'alphabet décidait sur des bougies
            # en retard de plusieurs minutes chaque heure). Les marchés déjà chargés ne coûtent qu'une requête publique.
            eligible.sort(key=lambda m: -float(self.states[m].quote_volume_24h or 0))
            wanted = list(dict.fromkeys(sorted(held) + eligible))  # positions détenues TOUJOURS rafraîchies
            stale = [m for m in wanted if m not in self.candles or
                     int(self.candles[m].index[-1]) + 2 * INTERVAL_MS <= now]
            if stale:
                await self.refresh_candles(selection_rafraichissement(stale, self._backfilled))
            if self.cadence == "glissante":
                # PATCH 23 (refonte) : bougies 5 min clôturées des marchés dont l'historique horaire est chargé ; la
                # décision qui suit lit la série glissante la plus récente (plus d'attente de l'heure pleine)
                await self.refresh_courtes([m for m in wanted if m in self.candles])
            async with self._verrou_decision:   # PATCH 23 (complément) : jamais en même temps qu'une réévaluation
                for ex in self.execs():
                    await self.manage_positions(ex)
                self._achats_du_cycle = 0
                await self.decide()
            self.maj_surveillance()          # PATCH 14 : nouvelles cotations et annonces -> surveillance renforcée
            self.sauver_evenementiel()
            self.sauver_apprentissage()
            await self.publish_graphs()  # PATCH 9 : fiche des positions (affichage seulement, jamais bloquant)
            await self.observer_horizons()   # PATCH 15 : horizons en observation (borné, jamais bloquant)
            if self.fournisseur_cf.a_relire:   # PATCH 28 : bougies publiques des refus anciens (≤ 6 requêtes/cycle)
                try:
                    await self.fournisseur_cf.relire(self.rest)
                except Exception:  # noqa: BLE001 — observation seule : jamais bloquant
                    log.warning("relecture des bougies du contrefactuel impossible")
            if self._achats_du_cycle and self.exec is not None:
                # PATCH 6 : protection posée ET relue IMMÉDIATEMENT après un achat (ou une exécution partielle),
                # sans attendre le cycle suivant ; une position non protégeable est notifiée tout de suite
                await self.manage_positions(self.exec)
        if self.real_exec is not None and now - self.last_recon_ms > 300_000 and (
                self.guardian.state == State.REAL or self.held_positions("real")):
            await self._reconcile_real()
        if self.guardian.state == State.RECONCILIATION and self.real_exchange is not None:
            if await self._reconcile_real():
                self.guardian.resume("engine", await self.preflight(for_real=True))
        self.snapshot()


def _load_state_key(s: Settings) -> bytes | None:
    k = s.read_secret("engine_state_key")
    if not k:
        log.warning("secrets/engine_state_key absent : intégrité de l'état non signée, réel impossible")
        return None
    register_secret(k)
    return k.encode()


async def main() -> None:  # pragma: no cover - point d'entrée de production
    setup_logging(os.environ.get("LOG_LEVEL", "INFO"))
    s = Settings()
    lock = InstanceLock(Path(s.db_path).with_suffix(".lock"))
    lock.acquire()
    db = Database(s.db_path)
    key, secret = s.read_secret("bitvavo_api_key"), s.read_secret("bitvavo_api_secret")
    public = BitvavoREST(s.bitvavo_rest_url)
    ck = s.read_secret("owner_command_key")
    if ck:
        register_secret(ck)
    store = Path(os.environ.get("NELYQOR_ENGINE_STATE_DIR", "/state")) / "etat_moteur.json"
    eng = Engine(s, db, public, state_key=_load_state_key(s), command_key=bytes.fromhex(ck) if ck else None,
                 store_path=store)
    if not eng.bases_separated():
        log.error("base du moteur, canal de commandes et affichage NON distincts : mode réel impossible")
    tg_token, tg_chat = s.read_secret("telegram_bot_token"), os.environ.get("TELEGRAM_CHAT_ID")
    ntfy_url = s.read_secret("ntfy_url")  # phase 7 : canal gratuit (le nom du sujet est le secret)
    for sec in (tg_token, ntfy_url):
        if sec:
            register_secret(sec)
    if (tg_token and tg_chat) or ntfy_url:
        eng.notifier = Notifier(db, eng.clock.now_ms, tg_token if tg_chat else None, tg_chat, ntfy_url=ntfy_url,
                            background=True)  # envois hors de la boucle (clôture phase 7)
    if key and secret and not eng.official_endpoints():
        log.error("clés présentes mais BITVAVO_REST_URL/WS_URL ne sont pas les points d'accès officiels : réel désactivé")
        key = secret = None
    if key and secret:
        real = BitvavoREST(s.bitvavo_rest_url, key, secret)
        try:
            await real.sync_time()
        except Exception:  # noqa: BLE001
            log.warning("synchronisation de l'horloge impossible")
        eng.attach_real_exchange(real)
    eng.start()
    if key and secret:
        from .market_data.bitvavo_ws import AccountStream

        await eng.refresh_markets()
        eur = [m for m, i in eng.markets.items() if i.quote == "EUR"]
        stream = AccountStream(s.bitvavo_ws_url, key, secret, eur, eng.on_ws_event, eng.on_ws_reconnect)
        asyncio.create_task(stream.run_forever())  # noqa: RUF006
    if os.environ.get("NELYQOR_WS_FEED", "1") != "0" and eng.official_endpoints():
        # carnet public horodaté (phase 8) : seulement contre l'API OFFICIELLE (jamais un faux service de test)
        from .market_data.ws_feed import FeedConfig, marches_ws
        eng.ws_feed = PublicBookFeed(s.bitvavo_ws_url, public.book, eng.clock.now_ms,
                                     FeedConfig(max_markets=marches_ws(os.environ.get("NELYQOR_WS_MARCHES"))))
        eng.ws_feed.clock_skew_ms = eng.clock_skew_ms
        try:
            await eng.refresh_markets()
            await eng.refresh_tickers()
        except Exception:  # noqa: BLE001 — Bitvavo injoignable au démarrage : la sélection se fera au 1er cycle
            log.warning("sélection initiale des marchés du WebSocket différée")
        eng.update_ws_markets(force=True)
        eng.ws_feed.on_trade = eng.hf_transaction  # PATCH 14 : transactions publiques -> analyse haute fréquence
        asyncio.create_task(eng.boucle_haute_frequence())  # noqa: RUF006 — analyse chaque seconde (calcul seulement)
        asyncio.create_task(eng.boucle_reactive())  # noqa: RUF006 — PATCH 23 : réévaluation immédiate sur événement
        asyncio.create_task(eng.ws_feed.run_forever())  # noqa: RUF006
    eng.on_frozen = lambda: os._exit(70)  # Docker relance le conteneur (restart: unless-stopped)
    asyncio.create_task(eng.vigil())  # noqa: RUF006 — arrêt d'urgence SSH et battement de cœur, boucle bloquée ou non
    failures = 0
    while True:
        try:
            await eng.step()
            failures = 0
        except Exception as e:  # noqa: BLE001
            if is_disk_full_error(e):
                # disque plein : transaction annulée (base intacte), écritures non critiques suspendues ; pas de
                # mise en pause du Guardian (son magasin peut être sur le même disque) : on réessaie au cycle suivant
                eng.on_disk_full(e)
                await asyncio.sleep(5)
                continue
            failures += 1
            log.exception("erreur de boucle", extra={"data": {"failures": failures}})
            if failures >= 5:
                eng.guardian.pause("engine", f"erreurs répétées : {type(e).__name__}")
                eng.notifier.notify("panne_prolongee", f"Moteur en erreur répétée : {type(e).__name__}")
            for _ in range(min(60, 2 ** failures) // 5 + 1):
                await eng.idle_tick()
                await asyncio.sleep(5)
        await eng.attendre_cycle(5)  # V2026.12 : 5 s, ou aussitôt qu'un stop est franchi (analyse à la seconde)


if __name__ == "__main__":  # pragma: no cover
    asyncio.run(main())
