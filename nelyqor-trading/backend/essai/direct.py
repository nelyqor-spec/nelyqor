"""PATCH 16 — moteur d'essai EN DIRECT sur les données PUBLIQUES de Bitvavo (aucune clé, aucun ordre réel).

Ce service :
- lit l'API publique de Bitvavo (marchés, carnets, bougies 1 min et 15 min) ; aucun point d'accès privé n'est appelé,
  aucune clé n'est chargée (``BitvavoREST`` construit SANS identifiants : toute requête privée est refusée) ;
- tient un cache PERSISTANT des bougies (``donnees.db``, même schéma que le moteur principal) avec l'heure de
  PREMIÈRE réception de chaque bougie ; une bougie révisée est comptée et horodatée à la révision, jamais remplacée
  en silence ; seules les bougies CLÔTURÉES sont gardées ;
- construit à chaque cycle un ``Instantane`` (carnets réels en profondeur + bougies 15 min + bougies 1 min pour les
  21 horizons) et le donne au ``MoteurEssai`` : chaque bras (méthode × 100 € / 500 €) décide, achète, vend, rachète,
  protège et se surveille dans SON espace isolé ;
- publie ``etat.json`` (écriture atomique) : bilans des bras, horizons, fraîcheur, durées de cycle, mémoire, CPU ;
- reprend après un arrêt à partir de ses bases (bras + cache).
Il n'importe pas le moteur principal et n'écrit que dans son dossier.

  python -m backend.essai.direct --dossier data/essai              # en continu
  python -m backend.essai.direct --dossier /tmp/e --duree-min 20    # durée bornée (vérifications CI)
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import resource
import signal
import time
from collections.abc import Mapping
from decimal import Decimal
from pathlib import Path
from types import MappingProxyType
from typing import Any

import pandas as pd

from ..core.logging import get_logger
from ..core.num import D
from ..market_data.models import MarketInfo
from ..storage.db import Database
from .horizons import HORIZONS_MIN, libelle
from .methodes import catalogue
from .moteur import Instantane, Livre, MoteurEssai

log = get_logger("essai.direct")
MIN = 60_000
Q = 15 * MIN
UNIVERS = ("BTC-EUR", "ADA-EUR", "ETH-EUR", "SOL-EUR", "XRP-EUR", "DOGE-EUR", "LTC-EUR", "DOT-EUR", "LINK-EUR",
           "AVAX-EUR", "NEAR-EUR", "BCH-EUR", "TRX-EUR")          # XLM exclu (attribution R11–R16)
GARDE_1M = 1_560                                                  # 26 h : horizon 24 h + marge
GARDE_15M = 800                                                   # > 8 jours : calibration MS (7 j + 24 h)
PROFONDEUR = 25


class SuiviPrix:
    """Meilleurs prix en DIRECT (canal public « ticker » du WebSocket Bitvavo, aucune clé) pour la surveillance à la
    seconde. Une coupure n'arrête rien : la surveillance repasse sur des carnets REST plus espacés."""

    def __init__(self, url: str, marches: list[str], horloge: Any) -> None:
        self.url, self.marches, self.horloge = url, marches, horloge
        self.prix: dict[str, tuple[Decimal, Decimal, int]] = {}      # marché -> (bid, ask, reçu_ms)
        self.connecte = False
        self.messages = 0
        self.connexions = 0
        self._arret = False

    def frais(self, m: str, t: int, max_ms: int = 2_000) -> tuple[Decimal, Decimal] | None:
        p = self.prix.get(m)
        if p is None or not self.connecte or t - p[2] > max_ms or p[2] > t:
            return None
        return p[0], p[1]

    def recevoir(self, msg: dict[str, Any]) -> None:
        if msg.get("event") != "ticker" or msg.get("market") not in self.marches:
            return
        try:
            bid, ask = D(str(msg["bestBid"])), D(str(msg["bestAsk"]))
        except (KeyError, ArithmeticError, ValueError):
            return
        if bid > 0 and ask > bid:
            self.prix[msg["market"]] = (bid, ask, self.horloge())
            self.messages += 1

    async def executer(self) -> None:  # pragma: no cover - réseau réel
        import websockets
        attente = 1.0
        while not self._arret:
            try:
                async with websockets.connect(self.url, ping_interval=20, ping_timeout=10) as ws:
                    self.connexions += 1
                    await ws.send(json.dumps({"action": "subscribe",
                                              "channels": [{"name": "ticker", "markets": self.marches}]}))
                    self.connecte, attente = True, 1.0
                    async for brut in ws:
                        self.recevoir(json.loads(brut))
            except Exception as e:  # noqa: BLE001 — reconnexion sur toute erreur
                log.warning("ticker WebSocket coupé", extra={"data": {"err": type(e).__name__}})
            self.connecte = False
            await asyncio.sleep(attente)
            attente = min(60.0, attente * 2)

    def arreter(self) -> None:
        self._arret = True


class CacheBougies:
    """Bougies clôturées, première réception conservée, révisions comptées (table ``candles``)."""

    def __init__(self, db: Database) -> None:
        self.db = db

    def dernier(self, m: str, iv: str) -> int | None:
        r = self.db.one("SELECT MAX(ts) t FROM candles WHERE market=? AND interval=?", (m, iv))
        return int(r["t"]) if r and r["t"] is not None else None

    def ecrire(self, m: str, iv: str, pas_ms: int, rows: list[list[Any]], recu: int) -> tuple[int, int]:
        cs = []
        for r in rows:
            try:
                ts, o, h, lo, c, v = int(r[0]), D(str(r[1])), D(str(r[2])), D(str(r[3])), D(str(r[4])), D(str(r[5]))
            except (ValueError, TypeError, ArithmeticError, IndexError):
                continue                                              # ligne illisible : ignorée, jamais devinée
            if ts + pas_ms > recu or ts % pas_ms or not (c > 0 and h >= lo > 0):
                continue                                              # en cours, désalignée ou incohérente
            cs.append((m, iv, ts, str(o), str(h), str(lo), str(c), str(v), recu, "bitvavo"))
        if not cs:
            return 0, 0
        lo_ts, hi_ts = min(x[2] for x in cs), max(x[2] for x in cs)
        with self.db.tx() as cx:
            old = {int(x["ts"]): (x["open"], x["high"], x["low"], x["close"], x["volume"]) for x in cx.execute(
                "SELECT ts, open, high, low, close, volume FROM candles WHERE market=? AND interval=? AND ts>=? "
                "AND ts<=?", (m, iv, lo_ts, hi_ts)).fetchall()}
            neuves = [x for x in cs if old.get(x[2]) != x[3:8]]
            revisions = sum(1 for x in neuves if x[2] in old)
            cx.executemany("INSERT INTO candles VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(market, interval, ts) DO "
                           "UPDATE SET open=excluded.open, high=excluded.high, low=excluded.low, close=excluded.close,"
                           " volume=excluded.volume, received_ms=excluded.received_ms", neuves)
        return len(neuves) - revisions, revisions

    def purger(self, m: str, iv: str, garder: int) -> None:
        self.db.exec("DELETE FROM candles WHERE market=? AND interval=? AND ts < (SELECT MIN(ts) FROM (SELECT ts FROM "
                     "candles WHERE market=? AND interval=? ORDER BY ts DESC LIMIT ?))", (m, iv, m, iv, garder))

    def cadre(self, m: str, iv: str) -> pd.DataFrame:
        rows = self.db.q("SELECT ts, open, high, low, close, volume, received_ms FROM candles WHERE market=? AND "
                         "interval=? ORDER BY ts", (m, iv))
        if not rows:
            return pd.DataFrame(columns=["open", "high", "low", "close", "volume", "recu_ms"])
        df = pd.DataFrame([{"ts": int(r["ts"]), "open": float(r["open"]), "high": float(r["high"]),
                            "low": float(r["low"]), "close": float(r["close"]), "volume": float(r["volume"]),
                            "recu_ms": int(r["received_ms"])} for r in rows]).set_index("ts")
        return df


class ServiceEssai:
    def __init__(self, dossier: Path, rest: Any, *, cycle_s: float = 60.0, univers: tuple[str, ...] = UNIVERS,
                 horloge: Any = None, methodes: list[Any] | None = None) -> None:
        self.dossier = Path(dossier)
        self.dossier.mkdir(parents=True, exist_ok=True)
        self.rest, self.cycle_s, self.univers = rest, cycle_s, univers
        self.horloge = horloge or (lambda: int(time.time() * 1000))
        self.db = Database(self.dossier / "donnees.db")
        self.cache = CacheBougies(self.db)
        self.methodes = methodes
        self.moteur: MoteurEssai | None = None
        self.marches: dict[str, MarketInfo] = {}
        self.mesures: dict[str, Any] = {"cycles": 0, "erreurs_source": 0, "durees_cycle_ms": [], "latences_ms": [],
                                        "revisions_bougies": 0, "livres_perimes": 0,
                                        "collectes_ms": [], "ages_livres_ms": [], "surveillances": 0,
                                        "surveillances_ws": 0, "surveillances_rest": 0, "surveillance_ms": [],
                                        "carnets_surveillance": 0}
        self._sem = asyncio.Semaphore(8)                              # requêtes simultanées vers la source
        self._verrou = asyncio.Lock()                                  # cycle et surveillance jamais simultanés
        self.suivi: SuiviPrix | None = None
        self.surveillance_s = float(os.environ.get("NELYQOR_ESSAI_SURVEILLANCE_S", "1"))
        self.repli_s = float(os.environ.get("NELYQOR_ESSAI_REPLI_S", "5"))
        self._dernier_repli = float("-inf")
        self._arret = False
        self._cpu0 = time.process_time()
        self._debut = time.time()

    async def demarrer(self) -> None:
        brut = await self.rest.markets()
        infos = {d["market"]: MarketInfo.from_bitvavo(d) for d in brut if d.get("market") in self.univers}
        self.marches = {m: i for m, i in infos.items() if i.is_trading}
        if not self.marches:
            raise RuntimeError("aucun marché de l'univers n'est ouvert")
        self.moteur = MoteurEssai(self.dossier / "bras", self.methodes if self.methodes is not None else catalogue(),
                                  list(self.marches.values()), self.horloge)
        log.info("moteur d'essai prêt", extra={"data": {"marches": sorted(self.marches),
                                                        "bras": sorted(self.moteur.bras)}})

    # ------------------------------------------------------------ données
    async def _bougies(self, m: str, iv: str, pas: int, garder: int, now: int) -> None:
        dernier = self.cache.dernier(m, iv)
        debut = (now // pas - garder) * pas if dernier is None else dernier - pas   # recouvrement : révisions vues
        while debut + pas <= now:
            fin = min(debut + 1440 * pas, now)
            rows = await self.rest.candles(m, iv, limit=1440, start=debut, end=fin)
            n, rev = self.cache.ecrire(m, iv, pas, rows, self.horloge())
            self.mesures["revisions_bougies"] += rev
            if fin >= now or not rows:
                break
            debut = fin
        self.cache.purger(m, iv, garder)

    async def _livre(self, m: str) -> Livre | None:
        b = await self.rest.book(m, depth=PROFONDEUR)
        recu = self.horloge()
        try:
            bids = tuple((D(str(p)), D(str(q))) for p, q, *_ in b.get("bids", []))
            asks = tuple((D(str(p)), D(str(q))) for p, q, *_ in b.get("asks", []))
        except (ValueError, TypeError, ArithmeticError):
            return None
        bids = tuple(x for x in bids if x[0] > 0 and x[1] > 0)
        asks = tuple(x for x in asks if x[0] > 0 and x[1] > 0)
        if not bids or not asks or bids[0][0] >= asks[0][0]:
            return None                                               # carnet vide ou croisé : refusé
        ts_ech = b.get("timestamp")
        if isinstance(ts_ech, (int, float)) and 0 < ts_ech <= recu:
            recu = int(ts_ech)                                        # âge mesuré depuis l'échange s'il est connu
        return Livre(bids[0][0], asks[0][0], Decimal(0), recu, bids, asks)

    async def _avec_garde(self, m: str, coro: Any) -> Any:
        async with self._sem:
            try:
                return await coro
            except Exception as e:  # noqa: BLE001 — un marché en échec n'arrête pas les autres
                self.mesures["erreurs_source"] += 1
                log.warning("source indisponible", extra={"data": {"market": m, "err": type(e).__name__}})
                return None

    async def _bougies_marche(self, m: str, now: int) -> None:
        await self._bougies(m, "1m", MIN, GARDE_1M, now)
        await self._bougies(m, "15m", Q, GARDE_15M, now)

    async def instantane(self) -> Instantane:
        """1) bougies de tous les marchés EN PARALLÈLE (budget de requêtes respecté par le client) ; 2) carnets EN
        DERNIER et en parallèle, au plus près de la décision (leur âge ne dépend plus de l'ordre des marchés)."""
        now = self.horloge()
        await asyncio.gather(*(self._avec_garde(m, self._bougies_marche(m, now)) for m in self.marches))
        b15 = {m: self.cache.cadre(m, "15m") for m in self.marches}
        b1 = {m: self.cache.cadre(m, "1m") for m in self.marches}
        res = await asyncio.gather(*(self._avec_garde(m, self._livre(m)) for m in self.marches))
        livres = {m: lv for m, lv in zip(self.marches, res, strict=True) if lv is not None}
        t = self.horloge()                                            # instant de DÉCISION : après réception
        return Instantane(t, MappingProxyType(livres), MappingProxyType(b15), 15, MappingProxyType(b1), 1)

    # ------------------------------------------------------------ boucle
    async def surveiller_une_fois(self) -> int:
        """Une passe de surveillance : marchés DÉTENUS seulement. Avec un prix WebSocket frais (≤ 2 s), un carnet
        complet n'est lu que si un stop peut se déclencher ou être relevé ; sans flux frais, carnets REST de tous les
        marchés détenus toutes les ``repli_s`` secondes. Retourne le nombre de carnets lus."""
        if self.moteur is None:
            return 0
        held = sorted(self.moteur.detenus())
        if not held:
            return 0
        t = self.horloge()
        besoin, source = [], "ws"
        for m in held:
            px = self.suivi.frais(m, t) if self.suivi is not None else None
            if px is None:
                source = "rest"
                if time.monotonic() - self._dernier_repli >= self.repli_s:
                    besoin.append(m)
            elif self.moteur.a_verifier(m, px[0]):
                besoin.append(m)
        if source == "rest" and besoin:
            self._dernier_repli = time.monotonic()
        if not besoin:
            return 0
        t0 = time.perf_counter()
        res = await asyncio.gather(*(self._avec_garde(m, self._livre(m)) for m in besoin))
        livres = {m: lv for m, lv in zip(besoin, res, strict=True) if lv is not None}
        if not livres:
            return 0
        inst = Instantane(self.horloge(), MappingProxyType(livres), MappingProxyType({}), 15)
        async with self._verrou:
            await self.moteur.surveiller(inst)
        self.mesures["surveillances"] += 1
        self.mesures[f"surveillances_{source}"] += 1
        self.mesures["carnets_surveillance"] += len(livres)
        self.mesures["surveillance_ms"].append(round((time.perf_counter() - t0) * 1000, 1))
        del self.mesures["surveillance_ms"][:-1000]
        return len(livres)

    async def boucle_surveillance(self) -> None:
        while not self._arret:
            debut = time.monotonic()
            try:
                await self.surveiller_une_fois()
            except Exception as e:  # noqa: BLE001 — la surveillance ne s'arrête jamais sur une erreur
                log.warning("surveillance en échec", extra={"data": {"err": f"{type(e).__name__}: {str(e)[:200]}"}})
            await asyncio.sleep(max(0.05, self.surveillance_s - (time.monotonic() - debut)))

    async def cycle(self) -> Instantane:
        assert self.moteur is not None
        async with self._verrou:
            return await self._cycle()

    async def _cycle(self) -> Instantane:
        assert self.moteur is not None
        t0 = time.perf_counter()
        inst = await self.instantane()
        self.mesures["livres_perimes"] += sum(1 for lv in inst.livres.values() if inst.t_ms - lv.recu_ms > 15_000)
        t1 = time.perf_counter()
        self.mesures["collectes_ms"].append(round((t1 - t0) * 1000, 1))
        self.mesures["ages_livres_ms"].append(max((inst.t_ms - lv.recu_ms for lv in inst.livres.values()), default=0))
        await self.moteur.cycle(inst)
        t2 = time.perf_counter()
        self.mesures["cycles"] += 1
        self.mesures["durees_cycle_ms"].append(round((t2 - t0) * 1000, 1))
        self.mesures["latences_ms"].append(round((t2 - t1) * 1000, 1))   # décision de tous les bras
        for k in ("durees_cycle_ms", "latences_ms", "collectes_ms", "ages_livres_ms"):
            del self.mesures[k][:-1000]
        self.publier(inst)
        return inst

    def publier(self, inst: Instantane) -> None:
        assert self.moteur is not None
        from .moteur import ContexteCausal
        ctx = ContexteCausal.construire(inst, {}, D(0), D(0))
        horizons = {m: {libelle(h): v for h, v in ctx.horizons(m).items()} for m in sorted(inst.livres)}
        dc, lat = self.mesures["durees_cycle_ms"], self.mesures["latences_ms"]
        ru = resource.getrusage(resource.RUSAGE_SELF)
        etat = {"t_ms": inst.t_ms, "simulation": True, "trading_reel": False,
                "bras": self.moteur.bilans(), "marches": sorted(self.marches),
                "fraicheur_livres_ms": {m: inst.t_ms - lv.recu_ms for m, lv in inst.livres.items()},
                "horizons": horizons, "nb_horizons": len(HORIZONS_MIN),
                "mesures": {"cycles": self.mesures["cycles"], "erreurs_source": self.mesures["erreurs_source"],
                            "revisions_bougies": self.mesures["revisions_bougies"],
                            "livres_perimes": self.mesures["livres_perimes"],
                            "cycle_ms_mediane": _q(dc, 0.5), "cycle_ms_p95": _q(dc, 0.95), "cycle_ms_max": max(dc),
                            "decision_ms_mediane": _q(lat, 0.5), "decision_ms_p95": _q(lat, 0.95),
                            "decision_ms_max": max(lat),
                            "collecte_ms_mediane": _q(self.mesures["collectes_ms"], 0.5),
                            "collecte_ms_p95": _q(self.mesures["collectes_ms"], 0.95),
                            "age_livre_max_ms_p95": _q(self.mesures["ages_livres_ms"], 0.95),
                            "surveillances": self.mesures["surveillances"],
                            "surveillances_ws": self.mesures["surveillances_ws"],
                            "surveillances_rest": self.mesures["surveillances_rest"],
                            "carnets_surveillance": self.mesures["carnets_surveillance"],
                            "surveillance_ms_p95": _q(self.mesures["surveillance_ms"], 0.95),
                            "surveillance_s": self.surveillance_s,
                            "ticker_ws": None if self.suivi is None else {
                                "connecte": self.suivi.connecte, "messages": self.suivi.messages,
                                "connexions": self.suivi.connexions}, "memoire_max_mo": round(ru.ru_maxrss / 1024, 1),
                            "cpu_s": round(time.process_time() - self._cpu0, 1),
                            "duree_s": round(time.time() - self._debut, 1)}}
        tmp = self.dossier / "etat.json.tmp"
        tmp.write_text(json.dumps(etat, ensure_ascii=False, default=str, indent=1))
        os.replace(tmp, self.dossier / "etat.json")

    async def executer(self, duree_s: float | None = None) -> None:
        await self.demarrer()
        fin = time.monotonic() + duree_s if duree_s else None
        taches = [asyncio.create_task(self.boucle_surveillance())]
        if self.suivi is not None:
            taches.append(asyncio.create_task(self.suivi.executer()))
        try:
            await self._boucle_cycles(fin)
        finally:
            self._arret = True
            if self.suivi is not None:
                self.suivi.arreter()
            for tache in taches:
                tache.cancel()
            await asyncio.gather(*taches, return_exceptions=True)

    async def _boucle_cycles(self, fin: float | None) -> None:
        while not self._arret and (fin is None or time.monotonic() < fin):
            debut = time.monotonic()
            try:
                inst = await self.cycle()
                b = self.moteur.bilans() if self.moteur else []
                log.info("cycle", extra={"data": {"t": inst.t_ms, "livres": len(inst.livres),
                                                  "achats": sum(x["achats"] for x in b),
                                                  "ventes": sum(x["ventes"] for x in b),
                                                  "erreurs": sum(x["erreurs"] for x in b)}})
            except Exception as e:  # noqa: BLE001 — jamais d'arrêt sur une panne de cycle ; journalisée
                self.mesures["erreurs_source"] += 1
                log.warning("cycle en échec", extra={"data": {"err": f"{type(e).__name__}: {str(e)[:200]}"}})
            while not self._arret and time.monotonic() - debut < self.cycle_s and (fin is None or time.monotonic() < fin):
                await asyncio.sleep(min(1.0, self.cycle_s - (time.monotonic() - debut)))

    def arreter(self, *_: Any) -> None:
        self._arret = True

    def fermer(self) -> None:
        if self.moteur is not None:
            self.moteur.fermer()
        self.db.close()


def _q(v: list[float], q: float) -> float | None:
    return round(float(pd.Series(v).quantile(q)), 1) if v else None


def bilans_texte(etat: Mapping[str, Any]) -> str:
    lignes = [f"{'bras':<14}{'valeur':>10}{'résultat':>10}{'achats':>8}{'ventes':>8}{'partiel':>8}{'stops':>7}"
              f"{'relev.':>7}{'frais':>8}"]
    for b in etat["bras"]:
        lignes.append(f"{b['nom']:<14}{b['valeur']:>10}{b['resultat']:>10}{b['achats']:>8}{b['ventes']:>8}"
                      f"{b['ventes_partielles']:>8}{b['stops_executes']:>7}{b['relevements_stop']:>7}"
                      f"{b['frais_eur']:>8}")
    return "\n".join(lignes)


async def principal(a: argparse.Namespace) -> int:
    from ..market_data.bitvavo_rest import BitvavoREST
    if os.environ.get("NELYQOR_ROLE") == "engine":
        raise SystemExit("le moteur d'essai ne tourne jamais avec le rôle du moteur principal")
    url = os.environ.get("NELYQOR_ESSAI_BITVAVO_URL") or os.environ.get("BITVAVO_REST_URL") \
        or "https://api.bitvavo.com/v2"
    rest = BitvavoREST(base_url=url)                                  # SANS clé : API publique seulement
    assert not rest.has_credentials
    rest.budget.reserve = 300  # PATCH 17 (P0) : quota IP de Bitvavo partagé ; priorité au moteur principal
    methodes = None
    if a.controle_mecanique:
        # CONTRÔLE MÉCANIQUE (CI) : témoin hasard qui achète à chaque barre 15 min et revend après 5 min, dans un
        # dossier SÉPARÉ. Vérifie achat / protection / vente / réentrée sur les VRAIS carnets ; ce n'est PAS une
        # méthode, il n'est jamais dans le catalogue et ne force aucune transaction des bras expérimentaux.
        from .methodes import Hasard
        from .moteur import SortieStopEtDuree
        methodes = [(Hasard(q=1.0, exclure=()), SortieStopEtDuree(5))]
    svc = ServiceEssai(Path(a.dossier), rest, cycle_s=a.cycle_s, methodes=methodes)
    ws = os.environ.get("NELYQOR_ESSAI_WS_URL", "wss://ws.bitvavo.com/v2/")
    if url.startswith("https://api.bitvavo.com") and ws:
        # prix en direct seulement contre l'API OFFICIELLE (jamais un faux service de test : repli REST)
        svc.suivi = SuiviPrix(ws, list(svc.univers), svc.horloge)
    boucle = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        boucle.add_signal_handler(sig, svc.arreter)
    try:
        await svc.executer(a.duree_min * 60 if a.duree_min else None)
    finally:
        svc.fermer()
        await rest.aclose()
    etat = json.loads((Path(a.dossier) / "etat.json").read_text()) if (Path(a.dossier) / "etat.json").exists() else {}
    if etat:
        print(bilans_texte(etat))
        print(json.dumps(etat["mesures"], ensure_ascii=False))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Moteur d'essai en direct (simulation isolée, données publiques)")
    ap.add_argument("--dossier", default=os.environ.get("NELYQOR_ESSAI_DIR", "data/essai"))
    ap.add_argument("--cycle-s", type=float, default=float(os.environ.get("NELYQOR_ESSAI_CYCLE_S", "60")))
    ap.add_argument("--duree-min", type=float, default=None)
    ap.add_argument("--controle-mecanique", action="store_true",
                    help="contrôle CI seulement : témoin hasard q=1, sortie à 5 min, dossier séparé")
    return asyncio.run(principal(ap.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
