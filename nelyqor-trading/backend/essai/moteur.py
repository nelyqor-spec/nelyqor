"""PATCH 16 — moteur d'essai INDÉPENDANT : chaque méthode est testée avec 100 € et 500 € fictifs, séparément.

Ce que le moteur garantit (TRANSMISSION_PATCH_16, moteur d'essai) :
- MÊMES composants que le moteur principal : ``ExecutionEngine`` (intentions atomiques, identifiants intention / ordre
  / exécution, UNKNOWN jamais resoumis), ``Guardian`` (limites dures), ``ProtectionManager`` (stop natif, jamais
  abaissé), ``Ledger`` (trésorerie reconstruite uniquement à partir des exécutions) ;
- espaces TOTALEMENT séparés : une base SQLite, un échange simulé, un Guardian, une trésorerie, des intentions, des
  exécutions, des positions et un journal PAR BRAS (méthode × capital). Une exception dans un bras ne touche aucun
  autre bras ; aucun bras ne lit la base d'un autre ; rien n'est écrit dans la base du moteur principal ;
- une seule implémentation pour l'historique et le direct : le moteur ne consomme que des ``Instantane`` (carnet +
  bougies reçues) ; le rejeu historique et une alimentation en direct ne diffèrent que par la source des instantanés ;
- contexte CAUSAL en lecture seule : bougies clôturées ET reçues avant l'instant de décision uniquement ;
- reprise après arrêt brutal : tout est relu de la base du bras (exécutions, méta des positions, stops jamais
  abaissés) ; l'échange simulé est reconstruit à partir du registre ;
- aucune promotion automatique vers le moteur principal : ce module n'est importé ni par ``runner.py`` ni par l'API,
  et ne sait pas écrire ailleurs que dans son répertoire d'essai.

Le trading réel est hors de portée : ``ExecutionEngine`` est toujours construit en mode « simulation », sur un
``SimulatedExchange`` ; aucun client réseau n'est créé ici."""
from __future__ import annotations

import copy
import hashlib
import json
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from types import MappingProxyType
from typing import Any, Protocol

import pandas as pd

from ..accounting.ledger import Fill, Ledger
from ..core.clock import new_id
from ..core.config import HardLimits
from ..core.num import ZERO, D
from ..execution.engine import ExecutionEngine, OrderRequest
from ..execution.protection import ProtectionManager
from ..execution.simulator import SimulatedExchange
from ..guardian.guardian import Guardian, IntentCheck, State
from ..market_data.models import MarketInfo
from ..portfolio.sizing import min_achat_protegeable
from ..storage.db import Database


# =============================================================== observations publiques (communes à tous les bras)
@dataclass(frozen=True)
class Livre:
    """Carnet tel que REÇU. ``niveaux_bid`` / ``niveaux_ask`` : niveaux réels (prix, quantité) quand la source les
    fournit (direct) ; sinon un niveau unique de ``profondeur_eur`` euros au meilleur prix (rejeu historique)."""
    bid: Decimal
    ask: Decimal
    profondeur_eur: Decimal  # profondeur affichée de chaque côté, en euros (si aucun niveau détaillé)
    recu_ms: int
    niveaux_bid: tuple[tuple[Decimal, Decimal], ...] = ()
    niveaux_ask: tuple[tuple[Decimal, Decimal], ...] = ()

    def bids(self) -> list[tuple[Decimal, Decimal]]:
        return list(self.niveaux_bid) or [(self.bid, self.profondeur_eur / self.bid)]

    def asks(self) -> list[tuple[Decimal, Decimal]]:
        return list(self.niveaux_ask) or [(self.ask, self.profondeur_eur / self.ask)]


@dataclass(frozen=True)
class Instantane:
    """Ce que le marché a publié et que le laboratoire a REÇU à ``t_ms``. ``bougies[m]`` : index ``ts`` (ouverture,
    ms), colonnes open, high, low, close, volume, recu_ms ; le contexte n'en expose que la partie causale."""
    t_ms: int
    livres: Mapping[str, Livre]
    bougies: Mapping[str, pd.DataFrame]
    cadence_min: int = 15
    bougies_fines: Mapping[str, pd.DataFrame] = field(default_factory=lambda: MappingProxyType({}))
    cadence_fine_min: int = 1


@dataclass(frozen=True)
class PositionVue:
    marche: str
    quantite: Decimal
    prix_moyen: Decimal
    entree_ms: int
    stop: Decimal
    horizon_min: int
    methode: str


@dataclass(frozen=True)
class ContexteCausal:
    """Lecture seule : bougies clôturées ET reçues au plus tard à ``t_ms`` ; livres reçus ; état du SEUL bras."""
    t_ms: int
    cadence_min: int
    bougies: Mapping[str, pd.DataFrame]
    livres: Mapping[str, Livre]
    positions: Mapping[str, PositionVue]
    tresorerie: Decimal
    valeur: Decimal
    bougies_fines: Mapping[str, pd.DataFrame] = field(default_factory=lambda: MappingProxyType({}))
    cadence_fine_min: int = 1
    dernieres_sorties: Mapping[str, int] = field(default_factory=lambda: MappingProxyType({}))
    _cache: dict[str, Any] = field(default_factory=dict, compare=False, repr=False)

    @staticmethod
    def _causal(bougies: Mapping[str, pd.DataFrame], cadence_min: int, t: int) -> dict[str, pd.DataFrame]:
        b = cadence_min * 60_000
        vues: dict[str, pd.DataFrame] = {}
        for m, df in bougies.items():
            if df.empty:
                vues[m] = df
                continue
            ok = (df.index.to_numpy() + b <= t) & (df["recu_ms"].to_numpy() <= t)
            vues[m] = df[ok]
        return vues

    @staticmethod
    def construire(inst: Instantane, positions: Mapping[str, PositionVue], tresorerie: Decimal,
                   valeur: Decimal, dernieres_sorties: Mapping[str, int] | None = None) -> ContexteCausal:
        vues = ContexteCausal._causal(inst.bougies, inst.cadence_min, inst.t_ms)
        fines = ContexteCausal._causal(inst.bougies_fines, inst.cadence_fine_min, inst.t_ms)
        livres = {m: lv for m, lv in inst.livres.items() if lv.recu_ms <= inst.t_ms}
        return ContexteCausal(inst.t_ms, inst.cadence_min, MappingProxyType(vues), MappingProxyType(livres),
                              MappingProxyType(dict(positions)), tresorerie, valeur, MappingProxyType(fines),
                              inst.cadence_fine_min, MappingProxyType(dict(dernieres_sorties or {})))

    def horizons(self, marche: str) -> dict[int, dict[str, Any]]:
        """Tableau des 21 horizons (``horizons.tableau_horizons``) sur les bougies FINES causales du marché ;
        horizons indisponibles signalés comme tels. Calculé une fois par contexte."""
        from .horizons import HORIZONS_MIN, disponible, tableau_horizons
        if marche not in self._cache:
            # horizons multiples de la cadence principale : bougies principales (historique plus long) ; les autres :
            # bougies fines. Un horizon sans source adaptée est INDISPONIBLE (jamais approché).
            out: dict[int, dict[str, Any]] = {}
            gros = self.bougies.get(marche)
            fin = self.bougies_fines.get(marche)
            for h in HORIZONS_MIN:
                if gros is not None and not gros.empty and disponible(h, self.cadence_min):
                    out.update(tableau_horizons(gros, self.cadence_min, self.t_ms, (h,)))
                elif fin is not None and not fin.empty and disponible(h, self.cadence_fine_min):
                    out.update(tableau_horizons(fin, self.cadence_fine_min, self.t_ms, (h,)))
                else:
                    out[h] = {"disponible": False, "rendement": None, "trou": None}
            self._cache[marche] = out
        return dict(self._cache[marche])


# =============================================================== interfaces des méthodes
@dataclass(frozen=True)
class Signal:
    marche: str
    score: float
    horizon_min: int
    stop: Decimal
    raison: str = ""


@dataclass(frozen=True)
class Sortie:
    vendre: bool
    nouveau_stop: Decimal | None = None  # relèvement uniquement : un stop plus bas est ignoré
    raison: str = ""


class Methode(Protocol):
    nom: str

    def evaluer(self, ctx: ContexteCausal) -> list[Signal]: ...


class MethodeClassement(Protocol):
    def classer(self, ctx: ContexteCausal, signaux: list[Signal]) -> list[Signal]: ...


class PolitiqueSortie(Protocol):
    def evaluer(self, ctx: ContexteCausal, position: PositionVue) -> Sortie: ...


def departage(t_ms: int, marche: str, graine: int = 20261205) -> int:
    """Départage DÉTERMINISTE et non alphabétique des égalités exactes : empreinte (graine, instant, marché). Le même
    instantané donne toujours le même ordre, quel que soit l'ordre de présentation des marchés."""
    h = hashlib.blake2b(f"{graine}|{t_ms}|{marche}".encode(), digest_size=8).digest()
    return int.from_bytes(h, "big")


class ClassementParScore:
    """Score décroissant ; égalité exacte -> ``departage`` (jamais l'ordre alphabétique ni l'ordre d'arrivée)."""

    def __init__(self, graine: int = 20261205) -> None:
        self.graine = graine

    def classer(self, ctx: ContexteCausal, signaux: list[Signal]) -> list[Signal]:
        return sorted(signaux, key=lambda s: (-s.score, departage(ctx.t_ms, s.marche, self.graine)))


class SortieStopEtDuree:
    """Politique de sortie par défaut : stop natif (posé par le moteur), durée maximale de l'horizon de détention."""

    def __init__(self, detention_max_min: int) -> None:
        self.detention_max_min = detention_max_min

    def evaluer(self, ctx: ContexteCausal, position: PositionVue) -> Sortie:
        if ctx.t_ms - position.entree_ms >= self.detention_max_min * 60_000:
            return Sortie(True, raison=f"durée maximale atteinte ({self.detention_max_min} min)")
        return Sortie(False)


# =============================================================== paramètres d'un bras (R16 candidat, proposé)
@dataclass(frozen=True)
class ParametresBras:
    fraction_nav: Decimal = D("0.10")
    plafond_eur: Decimal = D("50")
    max_positions: int = 1
    max_par_crypto: int = 1           # contrat : ≤ 2 si horizons différents ; 1 tant que le registre agrège
    reserve: Decimal = D("0.02")
    glissement_protection: Decimal = D("0.005")
    frais_taker: Decimal = D("0.0025")
    # PROTECTION INDÉPENDANTE DES MÉTHODES (identique pour tous les bras, témoins compris) : perte maximale admise
    # par position (le stop de la méthode est gardé s'il est plus serré), puis SUIVI à distance constante : le stop
    # monte avec le meilleur prix acheteur, jamais ne descend.
    perte_max_protection: Decimal = D("0.08")
    suivi_protection: bool = True
    # fraîcheur exigée d'un carnet pour ACHETER (même borne que le Guardian, max_stale_ms) ; pour protéger / vendre,
    # le Guardian tolère jusqu'à max_stale_ms_protective_exit
    fraicheur_achat_ms: int = 15_000
    fraicheur_protection_ms: int = 120_000


@dataclass
class Bilan:
    nom: str
    capital: Decimal
    valeur: Decimal = ZERO
    tresorerie: Decimal = ZERO
    achats: int = 0
    ventes: int = 0
    frais_eur: Decimal = ZERO
    abstentions: dict[str, int] = field(default_factory=dict)
    baisse_max: float = 0.0
    erreurs: int = 0
    pause: bool = False
    ventes_partielles: int = 0
    relevements_stop: int = 0
    stops_executes: int = 0
    evaluations: int = 0          # appels de la méthode (analyse effective, même sans signal)
    signaux: int = 0              # signaux d'entrée émis par la méthode (avant les garde-fous)
    surveillances: int = 0        # passages de la surveillance rapide (≈ 1 s) — non persisté (mesure de session)
    demarrages: int = 0           # démarrages du bras (persisté)
    depuis_ms: int = 0            # premier démarrage enregistré (persisté)

    def dict(self) -> dict[str, Any]:
        return {"nom": self.nom, "capital": str(self.capital), "valeur": str(self.valeur.quantize(D("0.01"))),
                "resultat": str((self.valeur - self.capital).quantize(D("0.01"))),
                "tresorerie": str(self.tresorerie.quantize(D("0.01"))), "achats": self.achats, "ventes": self.ventes,
                "frais_eur": str(self.frais_eur.quantize(D("0.01"))), "abstentions": dict(self.abstentions),
                "baisse_max": round(self.baisse_max, 6), "erreurs": self.erreurs, "pause": self.pause,
                "ventes_partielles": self.ventes_partielles, "relevements_stop": self.relevements_stop,
                "stops_executes": self.stops_executes, "evaluations": self.evaluations, "signaux": self.signaux,
                "surveillances": self.surveillances, "demarrages": self.demarrages, "depuis_ms": self.depuis_ms}


# =============================================================== un bras = un espace isolé
class Bras:
    def __init__(self, racine: Path, methode: Methode, capital: Decimal, marches: list[MarketInfo],
                 horloge: Any, *, classement: MethodeClassement | None = None,
                 sortie: PolitiqueSortie | None = None, params: ParametresBras | None = None,
                 limites: HardLimits | None = None, cle_etat: bytes = b"essai-cle-etat-locale-non-secrete-0001") -> None:
        self.nom = f"{methode.nom}_{int(capital)}"
        self.methode, self.capital = methode, D(capital)
        self.classement = classement or ClassementParScore()
        self.sortie = sortie or SortieStopEtDuree(240)
        self.p = params or ParametresBras()
        self.marches = {m.market: m for m in marches}
        self.horloge = horloge
        self.dossier = Path(racine) / self.nom
        self.dossier.mkdir(parents=True, exist_ok=True)
        self.db = Database(self.dossier / "essai.db")
        self.g = Guardian(self.db, limites or HardLimits.load(), real_server_flag=False, role="engine",
                          now_ms=horloge, state_key=cle_etat)
        self.g.init_state()
        led = self._registre()
        soldes: dict[str, Decimal] = {"EUR": led.s.cash.get("EUR", ZERO)}
        for sym, pos in led.s.positions.items():
            if pos.qty > 0:
                soldes[sym] = pos.qty
        self.sim = SimulatedExchange(list(self.marches.values()), soldes, now_ms=horloge,
                                     taker_fee=self.p.frais_taker)
        self.ex = ExecutionEngine(self.db, self.sim, self.g, self.marches, "simulation", 7, horloge,
                                  taker_fee=self.p.frais_taker)
        self.protection = ProtectionManager(self.ex)
        self._apres_reconstruction()
        self.bilan = Bilan(self.nom, self.capital)
        self._pic = float(self.capital)
        self._restaurer_bilan()

    # ------------------------------------------------------------ compteurs persistants (V2026.12)
    COMPTEURS = ("achats", "ventes", "erreurs", "ventes_partielles", "relevements_stop", "stops_executes",
                 "evaluations", "signaux")

    def _restaurer_bilan(self) -> None:
        """Compteurs et abstentions relus de la base du bras : un redémarrage ne remet RIEN à zéro."""
        d = self.db.kv_get("bilan_compteurs", {}) or {}
        for k in self.COMPTEURS:
            setattr(self.bilan, k, int(d.get(k, 0) or 0))
        self.bilan.abstentions = {str(k): int(v) for k, v in (d.get("abstentions") or {}).items()}
        self.bilan.baisse_max = float(d.get("baisse_max", 0.0) or 0.0)
        self._pic = max(float(self.capital), float(d.get("pic", 0.0) or 0.0))
        self.bilan.demarrages = int(d.get("demarrages", 0) or 0) + 1
        self.bilan.depuis_ms = int(d.get("depuis_ms") or self.horloge())
        self.sauver_bilan(self.horloge())

    def sauver_bilan(self, t: int) -> None:
        d: dict[str, Any] = {k: getattr(self.bilan, k) for k in self.COMPTEURS}
        d.update(abstentions=dict(self.bilan.abstentions), baisse_max=self.bilan.baisse_max, pic=self._pic,
                 demarrages=self.bilan.demarrages, depuis_ms=self.bilan.depuis_ms)
        self.db.kv_set("bilan_compteurs", d, t)

    # ------------------------------------------------------------ état relu de la base du bras
    def _registre(self) -> Ledger:
        led = Ledger(self.capital)
        for f in self.db.q("SELECT * FROM fills WHERE mode='simulation' ORDER BY ts, rowid"):
            led.apply_fill(Fill(f["ts"], f["market"], f["side"], D(f["amount"]), D(f["price"]), D(f["fee"]),
                                f["fee_currency"], D(f["fee_eur"]) if f["fee_eur"] else None, f["id"]))
        return led

    def _apres_reconstruction(self) -> None:
        """Après un arrêt brutal, l'échange SIMULÉ est reconstruit vide d'ordres : les ordres ouverts qu'il portait
        n'existent plus. Ils sont clos explicitement (jamais « oubliés ») ; les stops sont reposés au cycle suivant à
        leur niveau mémorisé (jamais plus bas). Les intentions PENDING / SUBMITTING / UNKNOWN restent à la charge de
        ``recover`` : jamais resoumises."""
        n = 0
        for r in self.db.q("SELECT id FROM intents WHERE mode='simulation' AND status IN ('new','partiallyFilled',"
                           "'awaitingTrigger')"):
            if r["id"] and not self._connu(r["id"]):
                self.db.exec("UPDATE intents SET status='canceled', reserved_quote='0', reserved_base='0', "
                             "last_error='échange simulé reconstruit après arrêt (essai)', updated_ms=? WHERE id=?",
                             (self.horloge(), r["id"]))
                n += 1
        if n:
            self.db.kv_set("reprises", int(self.db.kv_get("reprises", 0) or 0) + 1, self.horloge())

    def _connu(self, intent_id: str) -> bool:
        row = self.db.one("SELECT exchange_order_id FROM intents WHERE id=?", (intent_id,))
        return bool(row and row["exchange_order_id"] in self.sim.orders)

    def meta(self) -> dict[str, dict[str, Any]]:
        return dict(self.db.kv_get("positions_meta", {}) or {})

    def positions(self, led: Ledger) -> dict[str, PositionVue]:
        meta = self.meta()
        out = {}
        for sym, p in led.s.positions.items():
            mk = f"{sym}-EUR"
            if p.qty <= 0 or mk not in self.marches:
                continue
            md = meta.get(mk, {})
            out[mk] = PositionVue(mk, p.qty, p.avg_cost, int(md.get("entree_ms") or 0), D(md.get("stop") or "0"),
                                  int(md.get("horizon_min") or 0), str(md.get("methode") or self.methode.nom))
        return out

    def _prix(self, inst: Instantane) -> dict[str, Decimal]:
        return {self.marches[m].base: lv.bid for m, lv in inst.livres.items() if m in self.marches}

    def _decision(self, t: int, marche: str, action: str, accepte: bool, raisons: list[str],
                  details: dict[str, Any], intent_id: str | None = None) -> None:
        if intent_id:
            details = {**details, "intent_id": intent_id}
        self.db.exec("INSERT INTO decisions(id,ts,mode,market,strategy,action,accepted,reasons,details,hypothetical)"
                     " VALUES(?,?,?,?,?,?,?,?,?,0)",
                     (new_id(), t, "simulation", marche, self.methode.nom, action, int(accepte),
                      json.dumps(raisons, ensure_ascii=False), json.dumps(details, default=str)))

    def _abstenir(self, t: int, marche: str, motif: str) -> None:
        self.bilan.abstentions[motif] = self.bilan.abstentions.get(motif, 0) + 1
        self._decision(t, marche, "attendre", False, [motif], {})

    def _check(self, inst: Instantane, m: str, side: str, montant: Decimal, entree: bool, led: Ledger,
               valeur: Decimal, expo_apres: Decimal) -> IntentCheck:
        lv = inst.livres[m]
        spread = (lv.ask - lv.bid) / ((lv.ask + lv.bid) / 2) * 10_000 if lv.ask > 0 and lv.bid > 0 else None
        mi = self.marches[m]
        return IntentCheck(m, side, "market", montant, entree, not entree, data_age_ms=max(0, inst.t_ms - lv.recu_ms),
                           market_trading=mi.is_trading, spread_bps=spread, min_order_quote=mi.min_order_quote,
                           min_order_base=mi.min_order_base, available_quote=led.s.cash.get("EUR", ZERO),
                           equity=valeur, exposure_after=expo_apres, position_after=montant if entree else ZERO,
                           mode="simulation")

    # ------------------------------------------------------------ surveillance rapide (≈ 1 s)
    def detenus(self) -> set[str]:
        return {f"{sym}-EUR" for sym, p in self._registre().s.positions.items()
                if p.qty > 0 and f"{sym}-EUR" in self.marches}

    async def _carnets_et_stops(self, inst: Instantane) -> None:
        """Carnets frais -> échange simulé ; déclenchement des stops ; reprise des ordres ; méta à jour."""
        t = inst.t_ms
        stops_avant = self._nb_stops_executes()
        for m, lv in inst.livres.items():
            if m in self.marches and lv.recu_ms <= t and t - lv.recu_ms <= self.p.fraicheur_protection_ms:
                self.sim.set_book(m, lv.bids(), lv.asks())
                self.sim.check_triggers(m)
        await self.ex.recover()
        await self.ex.refresh_open()
        n = self._nb_stops_executes() - stops_avant
        self.bilan.stops_executes += n
        self._purger_meta(t)
        self._reconstituer_meta(t)
        if n:
            self.sauver_bilan(t)

    def _suivre(self, inst: Instantane, positions: Mapping[str, PositionVue]) -> dict[str, PositionVue]:
        """Suivi de la protection indépendante : relèvement à distance constante du meilleur prix acheteur."""
        t = inst.t_ms
        if not self.p.suivi_protection:
            return dict(positions)
        meta = self.meta()
        change = False
        for mk, pos in positions.items():
            lvs = inst.livres.get(mk)
            dist = D(str(meta.get(mk, {}).get("distance") or "0"))
            if lvs is None or dist <= 0 or t - lvs.recu_ms > self.p.fraicheur_protection_ms:
                continue
            cible = lvs.bid - dist
            if cible > pos.stop:
                meta.setdefault(mk, {})["stop"] = str(cible)
                self.bilan.relevements_stop += 1
                change = True
        if change:
            self.db.kv_set("positions_meta", meta, t)
        return self.positions(self._registre())

    async def _poser_stops(self, inst: Instantane, positions: Mapping[str, PositionVue]) -> None:
        t = inst.t_ms
        for mk, pos in positions.items():
            lvp = inst.livres.get(mk)
            if lvp is not None and pos.stop > 0 and t - lvp.recu_ms <= self.p.fraicheur_protection_ms:
                await self.protection.ensure(mk, pos.quantite, pos.stop, lvp.bid)

    def a_verifier(self, m: str, bid: Decimal, marge: Decimal = D("0.002")) -> bool:
        """Faut-il un carnet complet pour ``m`` ? Oui si le meilleur prix acheteur approche le stop (déclenchement
        possible) ou si le suivi relèverait le stop. Sinon rien ne peut changer : aucune requête n'est faite."""
        if m not in self.detenus():
            return False
        md = self.meta().get(m, {})
        stop, dist = D(str(md.get("stop") or "0")), D(str(md.get("distance") or "0"))
        if stop <= 0:
            return True                                   # protection à (re)poser
        return bid <= stop * (1 + marge) or (self.p.suivi_protection and dist > 0 and bid - dist > stop)

    async def surveiller(self, inst: Instantane) -> None:
        """Surveillance RAPIDE des positions (sans décision de méthode, sans entrée) : stops déclenchés sur le carnet
        frais, suivi relevé, stops reposés. Ne fait rien si aucun carnet frais ne concerne une position détenue."""
        if not (self.detenus() & set(inst.livres)):
            return
        self.bilan.surveillances += 1
        await self._carnets_et_stops(inst)
        positions = {m: p for m, p in self.positions(self._registre()).items() if m in inst.livres}
        positions = {m: p for m, p in self._suivre(inst, positions).items() if m in inst.livres}
        await self._poser_stops(inst, positions)
        self.sauver_bilan(inst.t_ms)

    # ------------------------------------------------------------ cycle
    async def cycle(self, inst: Instantane) -> None:
        t = inst.t_ms
        await self._carnets_et_stops(inst)
        led = self._registre()
        px = self._prix(inst)
        valeur = led.value_eur(px)
        positions = self.positions(led)
        ctx = ContexteCausal.construire(inst, positions, led.s.cash.get("EUR", ZERO), valeur, self._sorties())
        # 1. sorties d'abord (la trésorerie ne vient QUE des ventes exécutées : registre relu ensuite)
        meta = self.meta()
        for mk, pos in positions.items():
            if mk not in inst.livres:
                continue
            if self._poussiere(mk, pos.quantite, inst):
                continue                                  # invendable : aucune tentative répétée
            so = self.sortie.evaluer(ctx, pos)
            if so.vendre:
                await self._vendre(inst, mk, pos, led, valeur, so.raison)
            elif so.nouveau_stop is not None and so.nouveau_stop > pos.stop:
                meta.setdefault(mk, {})["stop"] = str(so.nouveau_stop)  # relèvement seulement
                self.db.kv_set("positions_meta", meta, t)
        led = self._registre()
        positions = self.positions(led)
        meta = self.meta()
        positions = self._suivre(inst, positions)
        await self._poser_stops(inst, positions)
        # 2. entrées
        valeur = led.value_eur(px)
        ctx = ContexteCausal.construire(inst, positions, led.s.cash.get("EUR", ZERO), valeur, self._sorties())
        if self.g.state not in (State.SIMULATION,):
            self.bilan.pause = True
            self._abstenir(t, "*", f"Guardian : {self.g.state.value}")
        elif self._occupees(positions, inst) < self.p.max_positions:
            bruts = self.methode.evaluer(ctx)
            self.bilan.evaluations += 1
            self.bilan.signaux += len(bruts)
            signaux = self.classement.classer(ctx, bruts)
            for s in signaux:
                if self._occupees(positions, inst) >= self.p.max_positions:
                    break
                if s.marche in positions:
                    # le registre agrège les quantités par crypto : une deuxième position (horizon différent) serait
                    # un RENFORCEMENT sous un seul stop. Tant que les sous-positions ne sont pas tenues séparément,
                    # elle est refusée (le contrat autorise « au plus 2 », il n'oblige pas).
                    self._abstenir(t, s.marche, "position déjà détenue sur cette crypto")
                    continue
                if await self._acheter(inst, s, led, valeur):
                    led = self._registre()
                    positions = self.positions(led)
        led = self._registre()
        valeur = led.value_eur(px)
        self.db.exec("INSERT OR REPLACE INTO equity_snapshots(ts,mode,equity_eur,cash_eur,positions_eur) "
                     "VALUES(?,?,?,?,?)", (t, "simulation", str(valeur), str(led.s.cash.get("EUR", ZERO)),
                                           str(valeur - led.s.cash.get("EUR", ZERO))))
        self._pic = max(self._pic, float(valeur))
        self.bilan.baisse_max = max(self.bilan.baisse_max, 1 - float(valeur) / self._pic if self._pic > 0 else 0)
        self.bilan.valeur, self.bilan.tresorerie = valeur, led.s.cash.get("EUR", ZERO)
        self.bilan.frais_eur = sum((D(f["fee_eur"] or f["fee"]) for f in self.db.q(
            "SELECT fee, fee_eur FROM fills WHERE mode='simulation'")), ZERO)
        self.sauver_bilan(t)

    async def _acheter(self, inst: Instantane, s: Signal, led: Ledger, valeur: Decimal) -> bool:
        t, m = inst.t_ms, s.marche
        lv, mi = inst.livres.get(m), self.marches.get(m)
        if lv is None or mi is None or lv.recu_ms > t:
            self._abstenir(t, m, "carnet non reçu")
            return False
        if t - lv.recu_ms > self.p.fraicheur_achat_ms:
            self._abstenir(t, m, "carnet périmé")
            return False
        # protection indépendante : le stop final n'est jamais plus large que la perte maximale admise
        plancher_stop = lv.ask * (1 - self.p.perte_max_protection)
        s = Signal(s.marche, s.score, s.horizon_min, max(s.stop, plancher_stop), s.raison)
        tres = led.s.cash.get("EUR", ZERO)
        montant = min(valeur * self.p.fraction_nav, self.p.plafond_eur,
                      (tres - valeur * self.p.reserve) / (1 + self.p.frais_taker))
        montant = mi.round_quote(max(ZERO, montant))
        min_prot = min_achat_protegeable(mi, lv.ask, s.stop, glissement=self.p.glissement_protection) \
            if s.stop > 0 else None
        plancher = max(mi.min_order_quote, min_prot or ZERO)
        if s.stop <= 0 or s.stop >= lv.bid:
            self._abstenir(t, m, "protection impossible (stop absent ou au-dessus du prix)")
            return False
        if montant < plancher:
            # jamais d'arrondi vers le haut : abstention si le minimum ou la protection n'est pas atteignable
            self._abstenir(t, m, "minimum protégeable non atteint")
            return False
        expo = valeur - tres + montant
        chk = self._check(inst, m, "buy", montant, True, led, valeur, expo)
        r = await self.ex.submit(OrderRequest(m, "buy", "market", amount_quote=montant, strategy=self.methode.nom,
                                              check=chk, purpose="entree", ref_price=lv.ask), tres)
        self._decision(t, m, "acheter", r.accepted, r.reasons or [s.raison],
                       {"score": s.score, "horizon_min": s.horizon_min, "stop": str(s.stop), "montant": str(montant)},
                       r.intent_id or None)
        if not r.accepted:
            self.bilan.abstentions["refus_execution"] = self.bilan.abstentions.get("refus_execution", 0) + 1
            return False
        self.bilan.achats += 1
        meta = self.meta()
        meta[m] = {"entree_ms": t, "stop": str(s.stop), "horizon_min": s.horizon_min, "methode": self.methode.nom,
                   "intent_id": r.intent_id, "distance": str(lv.ask - s.stop)}
        self.db.kv_set("positions_meta", meta, t)
        qty = self._registre().s.positions.get(mi.base)
        if qty is not None and qty.qty > 0:
            await self.protection.ensure(m, qty.qty, s.stop, lv.bid)
        return True

    async def _vendre(self, inst: Instantane, m: str, pos: PositionVue, led: Ledger, valeur: Decimal,
                      raison: str) -> None:
        t, mi, lv = inst.t_ms, self.marches[m], inst.livres[m]
        qty = mi.round_amount(pos.quantite)
        chk = self._check(inst, m, "sell", qty * lv.bid, False, led, valeur, ZERO)
        chk.sell_amount_base, chk.base_free_for_sale = qty, qty
        pre = self.g.check(chk)
        if not pre.allowed:
            self._decision(t, m, "vendre", False, ["vente refusée AVANT annulation du stop", *pre.reasons], {})
            return
        ok, why = await self.protection.release_for_exit(m)
        if not ok:
            self._decision(t, m, "vendre", False, [why], {})
            return
        if self._registre().s.positions.get(mi.base) is None:
            return
        r = await self.ex.submit(OrderRequest(m, "sell", "market", amount=qty, strategy=self.methode.nom,
                                              is_entry=False, is_protective=True, position_qty=pos.quantite,
                                              purpose="sortie", ref_price=lv.bid, check=chk), led.s.cash.get("EUR", ZERO))
        self._decision(t, m, "vendre", r.accepted, [raison, *r.reasons], {}, r.intent_id or None)
        if not r.accepted:
            if pos.stop > 0:
                await self.protection.ensure(m, pos.quantite, pos.stop, lv.bid)  # repose immédiate
            return
        self.bilan.ventes += 1
        reste = self._registre().s.positions.get(mi.base)
        meta = self.meta()
        if reste is not None and reste.qty > 0:
            # VENTE PARTIELLE (profondeur insuffisante) : seule la quantité EXÉCUTÉE a été comptée ; le reliquat garde
            # sa méta et son stop (reposé au cycle suivant sur la quantité restante), jamais oublié
            self.bilan.ventes_partielles += 1
            meta.setdefault(m, {})["reliquat_depuis_ms"] = t
            self._decision(t, m, "vendre", True, [f"vente partielle : reliquat {reste.qty} conservé et protégé"],
                           {"reliquat": str(reste.qty)}, r.intent_id or None)
        else:
            meta.pop(m, None)
            self._noter_sortie(m, t)
        self.db.kv_set("positions_meta", meta, t)

    def _sorties(self) -> dict[str, int]:
        return dict(self.db.kv_get("dernieres_sorties", {}) or {})

    def _noter_sortie(self, m: str, t: int) -> None:
        d = self._sorties()
        d[m] = t
        self.db.kv_set("dernieres_sorties", d, t)

    def _reconstituer_meta(self, t: int) -> None:
        """Position présente au registre SANS méta (ordre UNKNOWN résolu plus tard, méta perdue lors d'un arrêt) :
        protection indépendante appliquée aussitôt (stop = prix moyen × (1 − perte maximale)), jamais abaissée."""
        meta = self.meta()
        led = self._registre()
        ajout = False
        for sym, p in led.s.positions.items():
            mk = f"{sym}-EUR"
            if p.qty > 0 and mk in self.marches and not meta.get(mk, {}).get("stop"):
                stop = p.avg_cost * (1 - self.p.perte_max_protection)
                meta[mk] = {**meta.get(mk, {}), "entree_ms": meta.get(mk, {}).get("entree_ms") or t,
                            "stop": str(stop), "distance": str(p.avg_cost - stop), "methode": self.methode.nom,
                            "reconstituee": True}
                ajout = True
                self._decision(t, mk, "proteger", True, ["méta absente : protection indépendante reconstituée"], {})
        if ajout:
            self.db.kv_set("positions_meta", meta, t)

    def _purger_meta(self, t: int) -> None:
        """Position soldée par son STOP (exécuté chez l'échange simulé) : méta retirée, sortie datée (carence)."""
        meta = self.meta()
        led = self._registre()
        soldes = [m for m in meta if m in self.marches
                  and (led.s.positions.get(self.marches[m].base) is None
                       or led.s.positions[self.marches[m].base].qty <= 0)]
        for m in soldes:
            meta.pop(m)
            self._noter_sortie(m, t)
        if soldes:
            self.db.kv_set("positions_meta", meta, t)

    def _nb_stops_executes(self) -> int:
        r = self.db.one("SELECT COUNT(*) n FROM intents WHERE order_type IN ('stopLoss','stopLossLimit') "
                        "AND status IN ('filled','partiallyFilled') AND side='sell'")
        return int(r["n"]) if r else 0

    def _poussiere(self, m: str, qty: Decimal, inst: Instantane) -> bool:
        """Reliquat invendable (sous les minimums Bitvavo) : ne compte pas comme position occupée, n'est jamais
        renforcé ; il reste valorisé et visible dans le registre."""
        mi, lv = self.marches[m], inst.livres.get(m)
        q = mi.round_amount(qty)
        return q < mi.min_order_base or (lv is not None and q * lv.bid < mi.min_order_quote)

    def _occupees(self, positions: Mapping[str, PositionVue], inst: Instantane) -> int:
        return sum(1 for m, p in positions.items() if not self._poussiere(m, p.quantite, inst))

    def fermer(self) -> None:
        self.db.close()


# =============================================================== le moteur : N bras, isolés
class MoteurEssai:
    def __init__(self, racine: Path, methodes: Iterable[Any], marches: list[MarketInfo], horloge: Any, *,
                 capitaux: tuple[int, ...] = (100, 500), **options: Any) -> None:
        """``methodes`` : objets ``Methode`` ou couples (méthode, politique de sortie). Chaque bras reçoit sa PROPRE
        copie de la méthode et de la politique : aucun état partagé entre 100 € et 500 € (isolation)."""
        self.racine = Path(racine)
        self.bras: dict[str, Bras] = {}
        for item in methodes:
            meth0, sortie0 = item if isinstance(item, tuple) else (item, options.get("sortie"))
            for c in capitaux:
                meth, sortie = copy.deepcopy((meth0, sortie0))
                opts = {**options, "sortie": sortie}
                b = Bras(self.racine, meth, D(c), marches, horloge, **opts)
                if b.nom in self.bras:
                    raise ValueError(f"bras en double : {b.nom}")
                self.bras[b.nom] = b
        self.durees_ms: list[float] = []

    async def cycle(self, inst: Instantane) -> None:
        t0 = time.perf_counter()
        for b in self.bras.values():
            try:
                await b.cycle(inst)
            except Exception as e:  # noqa: BLE001 — isolation : un bras en échec n'arrête pas les autres
                b.bilan.erreurs += 1
                b.db.kv_set("derniere_erreur", f"{type(e).__name__}: {str(e)[:200]}", inst.t_ms)
        self.durees_ms.append((time.perf_counter() - t0) * 1000)

    def detenus(self) -> set[str]:
        out: set[str] = set()
        for b in self.bras.values():
            out |= b.detenus()
        return out

    def a_verifier(self, m: str, bid: Decimal) -> bool:
        return any(b.a_verifier(m, bid) for b in self.bras.values())

    async def surveiller(self, inst: Instantane) -> None:
        for b in self.bras.values():
            try:
                await b.surveiller(inst)
            except Exception as e:  # noqa: BLE001 — isolation
                b.bilan.erreurs += 1
                b.db.kv_set("derniere_erreur", f"{type(e).__name__}: {str(e)[:200]}", inst.t_ms)

    async def rejouer(self, instantanes: Iterable[Instantane]) -> None:
        for inst in instantanes:
            await self.cycle(inst)

    def bilans(self) -> list[dict[str, Any]]:
        return [{**b.bilan.dict(), "positions": sorted(b.detenus())} for b in self.bras.values()]

    def fermer(self) -> None:
        for b in self.bras.values():
            b.fermer()


# =============================================================== rejeu historique : instantanés depuis des bougies
def instantanes_historiques(bougies: Mapping[str, pd.DataFrame], *, cadence_min: int = 15, demi_ecart: float = 0.0005,
                            profondeur_eur: Decimal = D("20000"), delai_reception_ms: int = 0,
                            pas: int = 1) -> Iterable[Instantane]:
    """Hypothèse documentée : le carnet du rejeu est reconstruit à la CLÔTURE de chaque bougie (bid/ask = clôture
    ∓ demi-écart) ; une bougie est réputée reçue ``delai_reception_ms`` après sa clôture (``recu_ms``) ; aucune
    information intra-bougie n'est utilisée. Les instants de décision sont les fins de bougie (+ délai)."""
    b = cadence_min * 60_000
    prep: dict[str, pd.DataFrame] = {}
    for m, df in bougies.items():
        d = df.copy()
        if "recu_ms" not in d.columns:
            d["recu_ms"] = d.index.to_numpy() + b + delai_reception_ms
        prep[m] = d
    instants = sorted({int(ts) + b + delai_reception_ms for d in prep.values() for ts in d.index})
    for t in instants[::pas]:
        livres = {}
        for m, d in prep.items():
            ts_c = t - b - delai_reception_ms
            if ts_c in d.index:
                c = float(d.at[ts_c, "close"])
                if c > 0:
                    mi = D(str(c))
                    livres[m] = Livre(mi * D(str(1 - demi_ecart)), mi * D(str(1 + demi_ecart)), profondeur_eur, t)
        yield Instantane(t, MappingProxyType(livres), MappingProxyType(prep), cadence_min)
